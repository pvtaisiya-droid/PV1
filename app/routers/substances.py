from datetime import date
from urllib.parse import urlencode

from app import models
from app.concurrency import lock_snapshot_inputs, protect_record
from app.unit_of_work import atomic_write
from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request, status
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import crud, schemas
from app.auth import require_any_permission
from app.concurrency import require_version
from app.database import get_db
from app.i18n import DEFAULT_LANGUAGE, translate
from app.product_register import normalized_text
from app.security import require_csrf
from app.templating import templates
from app.ui_helpers import redirect_with_message


router = APIRouter()


def parse_registration_dates(values: list[str] | None) -> list[date] | None:
    if values is None:
        return None
    try:
        return [date.fromisoformat(value) for value in values if value]
    except ValueError as exc:
        raise ValueError("Enter a valid international registration date.") from exc


def product_setup_substance_result(request, substance, partner_id, message, *, inline):
    if inline:
        return JSONResponse({
            "id": substance.id,
            "name": substance.substance_name,
            "inn": substance.inn_name,
            "dates": [
                {"id": row.id, "label": row.registration_date.strftime("%d.%m.%Y")}
                for row in substance.international_registration_dates
            ],
            "message": translate(message, getattr(request.state, "lang", DEFAULT_LANGUAGE)),
        })
    params = {"substance_id": substance.id, "partner_id": partner_id}
    return redirect_with_message(f"/products/new?{urlencode(params)}", message=message)


@router.get("/substances", response_class=HTMLResponse)
def substances_page(request: Request, db: Session = Depends(get_db)):
    return templates.TemplateResponse(
        request,
        "substances.html",
        {
            "request": request,
            "substances": crud.list_substances(db),
            "products": crud.list_products(db),
            "active_page": "substances",
            "message": request.query_params.get("message"),
            "error": request.query_params.get("error"),
            "validation": request.query_params.get("validation"),
        },
    )


@router.post(
    "/substances",
    dependencies=[Depends(require_any_permission("manage_reference_data", "create"))],
)
def create_substance_form(
    request: Request,
    substance_name: str = Form(...),
    inn_name: str | None = Form(None),
    cas_number: str | None = Form(None),
    atc_code: str | None = Form(None),
    substance_type: str | None = Form("active"),
    international_registration_dates: list[str] | None = Form(None),
    product_setup: bool = Form(False),
    product_setup_inline: bool = Form(False),
    partner_id: str = Form(""),
    csrf: str = Form(""),
    db: Session = Depends(get_db),
):
    return_path = "/substances"
    inline = product_setup and product_setup_inline

    def failure(message, *, error=False):
        if inline:
            return JSONResponse(
                {"message": translate(message, getattr(request.state, "lang", DEFAULT_LANGUAGE))},
                status_code=422,
            )
        return redirect_with_message(return_path, **{"error" if error else "validation": message})

    if product_setup:
        require_csrf(request, csrf)
        params = {"register_inn": "1", "search": substance_name.strip(), "partner_id": partner_id}
        return_path = f"/products/new?{urlencode({key: value for key, value in params.items() if value})}"
    if not substance_name.strip():
        return failure("Substance name is required.")
    try:
        if product_setup:
            names = {normalized_text(substance_name), normalized_text(inn_name)} - {""}
            lock_snapshot_inputs(db, ("Substance",))
            existing = next((
                row for row in crud.list_substances(db)
                if names.intersection((normalized_text(row.substance_name), normalized_text(row.inn_name)))
            ), None)
            if existing:
                return product_setup_substance_result(
                    request, existing, partner_id, "The INN is already in the list. The existing entry was selected.",
                    inline=inline,
                )
        substance = crud.create_substance(
            db,
            schemas.SubstanceCreate(
                substance_name=substance_name.strip(),
                inn_name=inn_name,
                cas_number=cas_number,
                atc_code=atc_code,
                substance_type=substance_type,
                international_registration_dates=parse_registration_dates(international_registration_dates),
            ),
        )
    except ValueError as exc:
        db.rollback()
        return failure(str(exc))
    except IntegrityError:
        db.rollback()
        return failure("Substance could not be saved.", error=True)
    if product_setup:
        return product_setup_substance_result(request, substance, partner_id, "Substance saved.", inline=inline)
    return redirect_with_message("/substances", message="Substance saved.")


@router.post(
    "/substances/{substance_id}/edit",
    dependencies=[Depends(require_any_permission("manage_reference_data", "edit"))],
)
def edit_substance_form(
    substance_id: str,
    substance_name: str = Form(...),
    inn_name: str | None = Form(None),
    cas_number: str | None = Form(None),
    atc_code: str | None = Form(None),
    substance_type: str | None = Form(None),
    international_registration_dates: list[str] | None = Form(None),
    expected_version: int = Form(..., ge=1),
    db: Session = Depends(get_db),
):
    substance = crud.get_substance(db, substance_id)
    if not substance:
        return redirect_with_message("/substances", error="Substance not found.")
    require_version(substance, expected_version)
    if not substance_name.strip():
        return redirect_with_message("/substances", validation="Substance name is required.")
    try:
        crud.update_substance(
            db,
            substance,
            schemas.SubstanceCreate(
                substance_name=substance_name.strip(),
                inn_name=inn_name,
                cas_number=cas_number if cas_number is not None else substance.cas_number,
                atc_code=atc_code,
                substance_type=(
                    substance_type if substance_type is not None else substance.substance_type
                ),
                international_registration_dates=parse_registration_dates(international_registration_dates),
            ),
        )
    except ValueError as exc:
        db.rollback()
        return redirect_with_message("/substances", validation=str(exc))
    except IntegrityError:
        db.rollback()
        return redirect_with_message("/substances", error="Substance could not be saved.")
    return redirect_with_message("/substances", message="Substance saved.")


@router.post(
    "/substances/{substance_id}/delete",
    dependencies=[Depends(require_any_permission("manage_reference_data", "soft_delete"))],
)
def delete_substance_form(
    substance_id: str,
    request: Request,
    delete_reason: str | None = Form(None),
    expected_version: int = Form(..., ge=1),
    db: Session = Depends(get_db),
):
    substance = crud.get_substance(db, substance_id)
    if not substance:
        return redirect_with_message("/substances", error="Substance not found.")
    require_version(substance, expected_version)
    current_user = getattr(request.state, "current_user", None)
    crud.delete_substance(
        db,
        substance,
        deleted_by_user_id=current_user.id if current_user else None,
        delete_reason=delete_reason,
    )
    return redirect_with_message("/substances", message="Substance deleted.")


@router.post(
    "/product-substances",
    dependencies=[Depends(require_any_permission("manage_reference_data", "create"))],
)
@atomic_write
def create_product_substance_form(
    product_id: str = Form(...),
    substance_id: str = Form(...),
    substance_role: str = Form("active"),
    is_primary: bool = Form(True),
    expected_product_version: int = Form(..., gt=0),
    db: Session = Depends(get_db),
):
    protect_record(db, models.Product, product_id, expected_product_version)
    validate_product_substance_references(db, product_id, substance_id)
    crud.create_product_substance(
        db,
        schemas.ProductSubstanceCreate(
            product_id=product_id,
            substance_id=substance_id,
            substance_role=substance_role,
            is_primary=is_primary,
        ),
    )
    return redirect_with_message("/substances", message="Substance linked to product.")


@router.get("/api/substances", response_model=list[schemas.SubstanceRead])
def api_list_substances(db: Session = Depends(get_db)):
    return crud.list_substances(db)


@router.post(
    "/api/substances",
    response_model=schemas.SubstanceRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_any_permission("manage_reference_data", "create"))],
)
def api_create_substance(payload: schemas.SubstanceCreate, db: Session = Depends(get_db)):
    return crud.create_substance(db, payload)


@router.get("/api/substances/{substance_id}", response_model=schemas.SubstanceRead)
def api_get_substance(substance_id: str, db: Session = Depends(get_db)):
    substance = crud.get_substance(db, substance_id)
    if not substance:
        raise HTTPException(status_code=404, detail="Substance not found")
    return substance


@router.put(
    "/api/substances/{substance_id}",
    response_model=schemas.SubstanceRead,
    dependencies=[Depends(require_any_permission("manage_reference_data", "edit"))],
)
def api_update_substance(
    substance_id: str,
    payload: schemas.SubstanceCreate,
    expected_version: int = Query(..., ge=1),
    db: Session = Depends(get_db),
):
    substance = crud.get_substance(db, substance_id)
    if not substance:
        raise HTTPException(status_code=404, detail="Substance not found")
    require_version(substance, expected_version)
    try:
        return crud.update_substance(db, substance, payload)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Substance could not be saved.") from exc


@router.delete(
    "/api/substances/{substance_id}",
    response_model=schemas.SubstanceRead,
    dependencies=[Depends(require_any_permission("manage_reference_data", "soft_delete"))],
)
def api_delete_substance(
    substance_id: str,
    request: Request,
    expected_version: int = Query(..., ge=1),
    db: Session = Depends(get_db),
):
    substance = crud.get_substance(db, substance_id)
    if not substance:
        raise HTTPException(status_code=404, detail="Substance not found")
    require_version(substance, expected_version)
    current_user = getattr(request.state, "current_user", None)
    return crud.delete_substance(
        db,
        substance,
        deleted_by_user_id=current_user.id if current_user else None,
    )


@router.post(
    "/api/product-substances",
    response_model=schemas.ProductSubstanceRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_any_permission("manage_reference_data", "create"))],
)
@atomic_write
def api_create_product_substance(
    payload: schemas.ProductSubstanceCreate,
    expected_product_version: int = Query(..., gt=0),
    db: Session = Depends(get_db),
):
    protect_record(db, models.Product, payload.product_id, expected_product_version)
    validate_product_substance_references(db, payload.product_id, payload.substance_id)
    return crud.create_product_substance(db, payload)


def validate_product_substance_references(
    db: Session,
    product_id: str,
    substance_id: str,
) -> None:
    if not crud.get_product(db, product_id):
        raise HTTPException(status_code=404, detail="Product not found")
    if not crud.get_substance(db, substance_id):
        raise HTTPException(status_code=404, detail="Substance not found")
