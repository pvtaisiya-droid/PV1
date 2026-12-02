"""Focused external-profile tests. All network traffic is synthetic loopback only."""
import base64
from copy import deepcopy
from datetime import datetime,timezone
import json
from pathlib import Path
from uuid import uuid4
import pytest
from tests.test_as2_local import run_engine,seed_artifact

PROJECT=Path(__file__).resolve().parents[1]


def test_prepared_profile_pin_validity_and_disabled_boundaries(tmp_path,monkeypatch):
    from app.as2_settings import configuration,base_url,config_hash
    from app.rzn_transport import readiness,certificate_info,require_send
    root=tmp_path/'prepared'
    result=run_engine('tools/rzn_test.py','prepare','--root',root)
    assert 'AS2RZNTEST' in result.stdout
    path=root/'config.json';cfg=configuration(path=path)
    assert cfg['b']['url']=='http://test-as2.roszdravnadzor.ru/as2'
    assert len(readiness(cfg))>=10
    assert not cfg['enabled']
    info=certificate_info(cfg['b'],datetime(2026,12,2,tzinfo=timezone.utc))
    assert info['not_after']=='2027-05-18T06:40:06+00:00'
    with pytest.raises(ValueError,match='истёк'):certificate_info(cfg['b'],datetime(2027,5,19,tzinfo=timezone.utc))
    bad=deepcopy(cfg['b']);bad['fingerprint']='0'*64
    with pytest.raises(ValueError,match='Отпечаток'):certificate_info(bad)
    assert base_url(cfg)=='http://127.0.0.1:18841'
    with pytest.raises(ValueError):base_url(cfg,'b')
    with pytest.raises(ValueError,match='заблокирована'):require_send(cfg)
    initial=config_hash(cfg);cfg['algorithms']['encryption']='aes_256_cbc'
    assert config_hash(cfg)!=initial
    data=json.loads(path.read_text('utf-8'))
    # A partner callback path is not a regional /mdn rule; it must be confirmed/allowlisted.
    data['versions'][0]['b']['mdn_url']='http://test-as2.roszdravnadzor.ru/confirmed-receipt-path'
    data['versions'][0]['allowed_mdn_callbacks']=[data['versions'][0]['b']['mdn_url']]
    path.write_text(json.dumps(data),'utf-8');configuration(path=path)
    data['versions'][0]['a']['as2_id']='AS2RZNTEST'
    path.write_text(json.dumps(data),'utf-8')
    with pytest.raises(ValueError,match='должен отличаться'):configuration(path=path)
    data['versions'][0]['a']['as2_id']=None
    data['versions'][0]['b']['url']='http://127.0.0.1:1/as2'
    path.write_text(json.dumps(data),'utf-8')
    with pytest.raises(ValueError,match='не соответствуют'):configuration(path=path)
    data['versions'][0]['contour']='rzn_prod';data['versions'][0]['enabled']=False
    path.write_text(json.dumps(data),'utf-8')
    with pytest.raises(ValueError,match='Продуктивный'):require_send(configuration(path=path))
    data['versions'][0]['enabled']=True;path.write_text(json.dumps(data),'utf-8')
    with pytest.raises(ValueError,match='Продуктивный'):configuration(path=path)


def test_real_synthetic_external_crypto_and_receipt_boundary(tmp_path):
    result=run_engine('tests/rzn_crypto_probe.py',tmp_path/'crypto')
    assert 'RZN_SYNTHETIC_HTTP_SHA1_3DES_BASE64_EXACT_BYTES_MDN_ACK_CONTROL_RECOVERY_OK' in result.stdout


def test_external_artifact_unknown_ack_monitor_and_backup_rejection(client,tmp_path,monkeypatch):
    from app.as2_settings import configuration,dumps,digest,config_hash
    from app import as2_queue as queue,models as m,operations_monitor as monitor
    from app.database import SessionLocal
    from tools.integration_snapshot import create
    from tests.test_as2_local import prepare,enqueue
    # Existing fixture creates a frozen revision and exact saved XML, no live data.
    cid,local,raw=seed_artifact(client)
    source=client.get(f'/api/cases/{cid}/revisions/{local["revision_id"]}').json()
    response=client.post(f'/api/cases/{cid}/revisions/{local["revision_id"]}/r3-artifacts',json=dict(
        idempotency_key=str(uuid4()),expected_revision_checksum=source['checksum'],sender_id='SYNTH-SENDER',receiver_id='SYNTH-RECEIVER',purpose='rzn_test',scenario='initial',reason='Synthetic external-purpose artifact'))
    assert response.status_code==200,response.text
    external=response.json();assert external['locally_valid']
    assert external['envelope']['purpose']=='rzn_test'
    assert client.get(external['download_url']).content
    stand=tmp_path/'stand';prepare(stand,monkeypatch);local_cfg=configuration()
    payload=dict(command_key=str(uuid4()),config_version='local-1',expected_xml_sha256=external['xml_sha256'],reason='Synthetic wrong contour isolation')
    response=client.post(f'/api/cases/{cid}/r3-artifacts/{external["id"]}/as2',json=payload)
    assert response.status_code==400 and 'назначением' in response.text
    profile=tmp_path/'external';run_engine('tools/rzn_test.py','prepare','--root',profile)
    monkeypatch.setenv('PV_AS2_CONFIG',str(profile/'config.json'));cfg=configuration()
    payload.update(config_version=cfg['version'],expected_xml_sha256=local['xml_sha256'])
    response=client.post(f'/api/cases/{cid}/r3-artifacts/{local["id"]}/as2',json=payload)
    assert response.status_code==400 and 'заблокирована' in response.text
    # Queue acceptance uses only synthetic IDs/certificates and loopback addresses.
    # No RZN configuration is activated and no engine/network is started here.
    from app import rzn_transport as policy
    cfg['a']=local_cfg['a'];cfg['b']=dict(local_cfg['b'])
    for k in ('key_file','password_file','token_file'):cfg['b'].pop(k)
    cfg.update(ca_file=local_cfg['ca_file'],xml_sender_id='SYNTH-SENDER',xml_receiver_id='SYNTH-RECEIVER',mdn_wait_seconds=30,ack_wait_seconds=60,wait_policy_basis='Synthetic test only',enabled=True)
    cfg['allowed_mdn_callbacks']=[cfg['b']['mdn_url']]
    monkeypatch.setattr(policy,'RZN_URL',cfg['b']['url']);monkeypatch.setattr(policy,'RZN_ID',cfg['b']['as2_id']);monkeypatch.setattr(policy,'RZN_PIN',cfg['b']['fingerprint'])
    runtime=dict(external_activation=dict(config_hash=config_hash(cfg),version=cfg['version'],author='synthetic',reason='Synthetic queue-only assertion'))
    data=dict(schema='pv1-as2-profile-2',active=cfg['version'],versions=[{k:v for k,v in cfg.items() if k!='_runtime'}],runtime=runtime)
    (profile/'config.json').write_text(dumps(data),'utf-8');cfg=configuration()
    response=client.post(f'/api/cases/{cid}/r3-artifacts/{local["id"]}/as2',json=payload)
    assert response.status_code==400 and 'назначением' in response.text
    payload.update(command_key=str(uuid4()),expected_xml_sha256=external['xml_sha256'])
    response=client.post(f'/api/cases/{cid}/r3-artifacts/{external["id"]}/as2',json=payload)
    assert response.status_code==200,response.text
    dispatch=response.json();assert dispatch['contour']=='rzn_test' and dispatch['state']=='queued'
    runtime['outgoing_disabled']=True;(profile/'config.json').write_text(dumps(data),'utf-8')
    # Even a payload shaped like the local contract must not become an RZN acceptance.
    raw=b'AS2 raw synthetic proof';body=b'{"profile":"pv1-local-ack-1","results":[{"code":"accepted"}]}'
    event=dict(seq=1,event_key='synthetic-external-ack',created_at=1,metadata=dict(engine_id='synthetic-engine',side='a',contour='rzn_test',kind='ack',trusted=True,config_version=cfg['version'],raw_sha256=digest(raw),payload_sha256=digest(body)),raw=base64.b64encode(raw).decode(),payload=base64.b64encode(body).decode())
    with SessionLocal() as db:
        row=queue.ingest(db,'synthetic-engine',event)
        assert row.processing_state=='review' and row.review_reason=='external_ack_requires_review' and row.dispatch_id is None
        assert queue.evidence(row,'raw')==raw and queue.evidence(row,'payload')==body
        assert db.query(m.AS2AckResult).count()==0 and db.query(m.OpsPublication).count()==0
        assert queue.ingest(db,'synthetic-engine',event).id==row.id
        event['seq']=2;event['metadata']['contour']='local_stand'
        with pytest.raises(ValueError,match='граница'):queue.ingest(db,'synthetic-engine',event)
    page=client.get('/as2');assert page.status_code==200
    assert cfg['b']['as2_id'] in page.text and 'Отправка заблокирована' in page.text
    assert 'Ответ получен, требуется разбор' in page.text
    assert 'control.token' not in page.text
    calls=[]
    def control(path,**kwargs):
        calls.append(kwargs.get('side'));return dict(engine_id='synthetic',certificates=[])
    monkeypatch.setattr(monitor.as2_adapter,'call',control)
    assert set(monitor.collect_health())=={'engine-a'} and calls==['a']
    from app import as2_worker
    as2_worker.step('synthetic-disabled-worker')
    assert all(side in (None,'a') for side in calls)
    destination=tmp_path/'backup'
    with pytest.raises(ValueError,match='All PV1 and local engine databases must exist'):
        create(PROJECT,tmp_path/'nonexistent.db',profile/'storage',profile/'config.json',destination,tmp_path/'secrets.enc','synthetic password not used',offline=True)
    assert not destination.exists()
