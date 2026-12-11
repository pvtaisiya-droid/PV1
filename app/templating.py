from pathlib import Path
import os

from fastapi.templating import Jinja2Templates

from app.auth import (
    template_available_users,
    template_current_roles,
    template_current_user,
    template_has_permission,
)
from app.i18n import template_lang_url, template_translate
from app.menu import template_sidebar_menu
from app.pagination import page_url
from app.product_search import medicine_picker_catalog
from app import psmf_text
from app.security import csrf_token
from app.pv_ux import (
    contract_attention,
    contract_next_actions,
    contract_quality,
    partner_attention,
    partner_next_actions,
    partner_quality,
    product_attention,
    product_next_actions,
    product_quality,
    related_count_label,
    status_class,
)


templates = Jinja2Templates(directory=str(Path(__file__).resolve().parent / "templates"))
templates.env.globals["_"] = template_translate
templates.env.globals["lang_url"] = template_lang_url
templates.env.globals["available_users"] = template_available_users
templates.env.globals["current_roles"] = template_current_roles
templates.env.globals["current_user"] = template_current_user
templates.env.globals["has_permission"] = template_has_permission
templates.env.globals["sidebar_menu"] = template_sidebar_menu
templates.env.globals["page_url"] = page_url
templates.env.globals["medicine_picker_catalog"] = medicine_picker_catalog
templates.env.globals["csrf_token"] = csrf_token
templates.env.globals["instance_label"] = os.getenv("PV_INSTANCE_LABEL", "")
from app import clinical_presentation as clinical_ui
templates.env.globals.update(clinical_label=clinical_ui.label,clinical_kind=clinical_ui.kind_label,
    clinical_display=clinical_ui.display,clinical_brief=clinical_ui.brief,clinical_structured=clinical_ui.structured,
    clinical_options=clinical_ui.OPTIONS)
templates.env.filters['from_json']=clinical_ui.decoded
templates.env.globals["pv_partner_quality"] = partner_quality
templates.env.globals["pv_partner_attention"] = partner_attention
templates.env.globals["pv_partner_next_actions"] = partner_next_actions
templates.env.globals["pv_product_quality"] = product_quality
templates.env.globals["pv_product_attention"] = product_attention
templates.env.globals["pv_product_next_actions"] = product_next_actions
templates.env.globals["pv_contract_quality"] = contract_quality
templates.env.globals["pv_contract_attention"] = contract_attention
templates.env.globals["pv_contract_next_actions"] = contract_next_actions
templates.env.globals["pv_status_class"] = status_class
templates.env.globals["pv_related_count"] = related_count_label
templates.env.filters["psmf_text"] = psmf_text.render_html
templates.env.filters["psmf_source"] = psmf_text.source_text
templates.env.tests["psmf_formatted"] = psmf_text.is_formatted
