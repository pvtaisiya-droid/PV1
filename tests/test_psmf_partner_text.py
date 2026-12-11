from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from pypdf import PdfReader

from tests.test_concurrent_forms import Forms


def test_individual_text_is_versioned_per_section_and_partner(client):
    from app import psmf
    from app.database import SessionLocal
    from app.models import Partner, PSMFBlock, PSMFComponent, PSMFPartnerBuild

    assert client.get('/psmf').status_code == 200
    with SessionLocal() as db:
        chapters = {
            component.code: component
            for component in db.query(PSMFComponent).filter_by(is_deleted=False)
        }
        section_id = chapters['6.3.4'].id
        chapter_id = chapters['6'].id
        annex_id = next(item.id for item in chapters.values() if item.component_type == 'ANNEX')
        partners = [
            Partner(partner_code='PSMF-PARTNER-A', partner_name='Тестовый партнёр Альфа'),
            Partner(partner_code='PSMF-PARTNER-B', partner_name='Тестовый партнёр Бета'),
        ]
        db.add_all(partners)
        psmf.current_version(chapters['6.3.4']).content = 'Общий текст для проверки порядка.'
        settings = psmf.get_psmf_settings(db)
        settings.final_build_requires_all_required_components_approved = False
        settings.allow_final_build_with_warnings_after_confirmation = True
        settings.enable_docx_export = settings.enable_pdf_export = True
        db.commit()
        partner_a, partner_b = (partner.id for partner in partners)
        section_status = chapters['6.3.4'].status
        annex_count = db.query(PSMFBlock).filter_by(component_id=annex_id).count()

    def create_url(component_id):
        return f'/psmf/components/{component_id}/partner-text'

    def open_block(component_id, partner_id):
        response = client.post(create_url(component_id), data={'partner_id': partner_id}, follow_redirects=False)
        assert response.status_code == 303
        path = response.headers['location']
        assert path.startswith('/psmf/blocks/') and path.endswith('/edit')
        return path

    def block_action(editor, action, data=None, page=None):
        url = editor.removesuffix('edit') + action
        forms = Forms(client.get(page or editor).text).forms
        result = client.post(url, data={**forms[url], **(data or {})}, follow_redirects=False)
        assert result.status_code == 303
        return result.headers['location']

    section_page = f'/psmf?tab=chapters&component_id={section_id}'
    for component_id in (chapter_id, section_id):
        path_with_partner = f'/psmf?tab=chapters&component_id={component_id}&partner_id={partner_a}'
        assert any(
            action.startswith(f'{create_url(component_id)}?')
            for action in Forms(client.get(path_with_partner).text).forms
        )
    assert create_url(annex_id) not in client.get(f'/psmf?tab=annexes&component_id={annex_id}').text
    for component_id, partner_id in ((annex_id, partner_a), (section_id, 'missing')):
        rejected = client.post(create_url(component_id), data={'partner_id': partner_id}, follow_redirects=False)
        assert 'error=' in rejected.headers['location']

    editor_a = open_block(section_id, partner_a)
    assert open_block(section_id, partner_a) == editor_a
    editor_b = open_block(section_id, partner_b)
    chapter_editor = open_block(chapter_id, partner_a)
    assert len({editor_a, editor_b, chapter_editor}) == 3
    assert 'PDF-документы приложения' not in client.get(editor_a).text
    assert 'error=' in block_action(editor_a, 'submit')

    initial_text = 'Утверждённый текст Альфы для проверки.'
    revised_text = 'Рабочая редакция текста Альфы.'
    other_text = 'Индивидуальный текст Беты для проверки.'
    assert 'message=' in block_action(editor_a, 'save', {'content': initial_text})
    assert 'message=' in block_action(editor_b, 'save', {'content': other_text})
    unselected = client.get(section_page).text
    first = client.get(f'{section_page}&partner_id={partner_a}&pane=partner').text
    second = client.get(f'{section_page}&partner_id={partner_b}').text
    assert initial_text not in unselected and other_text not in unselected
    assert initial_text in first and other_text not in first
    assert other_text in second and initial_text not in second
    assert all('Общий текст для проверки порядка.' in page for page in (unselected, first, second))
    assert 'data-pane="partner"' in first and 'К двум частям' in first

    def preview(partner_id):
        return client.get(f'/psmf/partner-preview/download?partner_id={partner_id}').text

    assert initial_text in preview(partner_a)
    assert other_text not in preview(partner_a)
    assert other_text in preview(partner_b)
    assert initial_text not in preview(partner_b)
    with SessionLocal() as db:
        final_rows = psmf.build_partner_psmf(db, partner_a, approved_partner_text_only=True)['rows']
        assert all(
            block_row['block'].block_type != psmf.PSMF_PARTNER_TEXT_BLOCK
            for row in final_rows for block_row in row['blocks']
        )

    assert 'message=' in block_action(editor_a, 'submit')
    approval_page = '/psmf?tab=approval'
    approval = client.get(approval_page).text
    assert editor_a in approval and 'Тестовый партнёр Альфа' in approval
    assert 'message=' in block_action(editor_a, 'return-revision', {'return_comment': 'Уточнить текст.'}, approval_page)
    assert 'message=' in block_action(editor_a, 'submit')
    assert 'message=' in block_action(editor_a, 'approve', page=approval_page)
    assert 'message=' in block_action(editor_a, 'new-version')
    assert 'message=' in block_action(editor_a, 'save', {'content': revised_text})

    for build_type, expected, excluded in (
        ('DRAFT', revised_text, initial_text),
        ('FINAL', initial_text, revised_text),
    ):
        form = Forms(client.get(f'/psmf?tab=partner&partner_id={partner_a}').text).forms['/psmf/partner-build']
        response = client.post('/psmf/partner-build', data={
            **form, 'partner_id': partner_a, 'build_type': build_type, 'confirm_warnings': 'true',
        }, follow_redirects=False)
        assert 'message=' in response.headers['location'], response.headers['location']
        with SessionLocal() as db:
            build = db.query(PSMFPartnerBuild).filter_by(partner_id=partner_a, build_type=build_type).one()
            [item] = [row for row in build.items if row.block_type == psmf.PSMF_PARTNER_TEXT_BLOCK]
            assert item.component_id == section_id
            assert item.included_content_snapshot == expected
            assert item.status == ('approved' if build_type == 'FINAL' else 'draft')
            package_path = Path(build.package_file_path)
            docx_path = Path(build.docx_file_path)
        with ZipFile(package_path) as package:
            [main_pdf] = [name for name in package.namelist() if 'основная_часть' in name]
            pdf = PdfReader(BytesIO(package.read(main_pdf)))
            pdf_text = '\n'.join(page.extract_text() for page in pdf.pages)
        with ZipFile(docx_path) as docx:
            docx_text = docx.read('word/document.xml').decode()
        for content in (pdf_text, docx_text):
            assert content.index('Общий текст для проверки порядка.') < content.index(expected)
            assert excluded not in content
            assert other_text not in content

    with SessionLocal() as db:
        assert db.get(PSMFComponent, section_id).status == section_status
        assert db.query(PSMFBlock).filter_by(component_id=annex_id).count() == annex_count



def test_workspace_saves_each_draft_independently(client):
    from app.database import SessionLocal
    from app.models import Partner, PSMFComponent

    assert client.get("/psmf").status_code == 200
    with SessionLocal() as db:
        component = db.query(PSMFComponent).filter_by(code="1.1", is_deleted=False).one()
        partner = Partner(partner_code="PSMF-SAVE", partner_name="Тест отдельного сохранения")
        db.add(partner)
        db.commit()
        component_id, partner_id = component.id, partner.id

    page = f"/psmf?tab=chapters&component_id={component_id}&partner_id={partner_id}"
    common_action = f"/psmf/components/{component_id}/save?partner_id={partner_id}"
    created = client.post(f"/psmf/components/{component_id}/partner-text?workspace=1",
                          data={"partner_id": partner_id}, follow_redirects=False)
    assert created.status_code == 303
    initial_forms = Forms(client.get(page).text).forms
    partner_action = next(action for action in initial_forms
                          if action.startswith("/psmf/blocks/") and "/save?" in action)
    json_headers = {"Accept": "application/json"}

    def save(action, fields, content, *, formatted=False):
        return client.post(
            action, headers=json_headers, follow_redirects=False,
            data={**fields, "content": content, "formatted": str(formatted).lower()},
        )

    common_fields = initial_forms[common_action]
    partner_fields = initial_forms[partner_action]
    saved_partner = save(partner_action, partner_fields, "Текст партнёра")
    assert saved_partner.status_code == 200
    partner_result = saved_partner.json()
    assert partner_result["content"] == "Текст партнёра"
    assert save(partner_action, partner_fields, "Устаревшая правка").status_code == 409
    assert save(common_action, common_fields, " ").status_code == 422

    saved_common = save(common_action, common_fields, "**Общий текст**", formatted=True)
    assert saved_common.status_code == 200
    common_result = saved_common.json()
    assert common_result["content"] == "**Общий текст**"
    assert common_result["formatted"] is True
    assert common_result["rendered"] == '<div class="psmf-formatted-text"><p><strong>Общий текст</strong></p></div>'

    updated_partner_fields = {
        **partner_fields,
        **{key: partner_result[key] for key in ("expected_version", "expected_content_version")},
    }
    assert save(partner_action, updated_partner_fields, "Новый текст партнёра").status_code == 200
    rendered = client.get(page).text
    assert "Новый текст партнёра" in rendered
    assert "<strong>Общий текст</strong>" in rendered
