"""One single-engine recovery rehearsal; no RZN requests and no real organization keys."""
import base64
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import subprocess
import sys
from uuid import uuid4
import httpx
import pytest
from tests.test_as2_local import PROJECT,ENGINE,FLAGS,seed_artifact,until
from tests.test_operations_recovery import ports
from tests.test_operations import write


def probe(command,**kwargs):
    result=subprocess.run([str(ENGINE),'tests/rzn_recovery_probe.py',command],input=json.dumps(kwargs),cwd=PROJECT,
        capture_output=True,text=True,encoding='utf-8',timeout=60,creationflags=FLAGS)
    kwargs.clear()  # do not expose a recovery passphrase in pytest argument introspection
    assert result.returncode==0,result.stdout+result.stderr
    return json.loads(result.stdout)


def test_restore_refuses_destination_inside_source(tmp_path,monkeypatch):
    # Preflight guard only; the two real rehearsals cover the archive/crypto path.
    from tools import integration_snapshot as snapshot
    manifest=dict(original_storage=str(tmp_path/'old-storage'),source_storage=str(tmp_path/'storage'),original_runtime=str(tmp_path/'runtime'))
    monkeypatch.setattr(snapshot,'verify',lambda path:manifest)
    monkeypatch.setattr(snapshot,'validate_layout',lambda *args:({},'rzn_test',('a',)))
    for location in manifest.values():
        destination=Path(location)/'must-not-exist'
        with pytest.raises(ValueError,match='overlaps source data'):
            snapshot.restore(tmp_path/'backup',destination,tmp_path/'missing-secret','not used by preflight',[19001,19002])
        assert not destination.exists()


def test_single_engine_offline_backup_and_running_restore(client,tmp_path,monkeypatch):
    from app.database import SessionLocal,engine
    from app import models as m,as2_queue,operations_monitor
    from app.config import get_settings
    from app.as2_settings import configuration,config_hash,public,dumps,base_url,receipt_base
    from app.as2_adapter import call
    from tests.conftest import TEST_ADMIN_LOGIN,TEST_ADMIN_PASSWORD
    from tests.recovery_network_guard import install
    root=tmp_path.parent/'r';root.mkdir();guard=root/'guard';guard.mkdir()
    shutil.copy2(PROJECT/'tests/recovery_network_guard.py',guard/'sitecustomize.py')
    audit=root/'denied-network.txt'
    monkeypatch.setenv('PYTHONPATH',str(guard));monkeypatch.setenv('PV_TEST_NETWORK_AUDIT',str(audit))
    undo=install();children={};restored=root/'restored';stop=restored/'worker.stop';cfg_restored=None
    def launch(role,python,arguments,env):
        with (restored/(role+'.log')).open('ab') as log:
            children[role]=subprocess.Popen([str(python),*arguments],cwd=restored/'source',env=env,stdout=log,stderr=log,creationflags=FLAGS)
    def stop_children():
        if not children:return
        stop.write_text('stop','ascii')
        if 'engine' in children and children['engine'].poll() is None:
            try:call('shutdown',{},cfg=cfg_restored)
            except Exception:pass
        for role,process in children.items():
            if role=='web' and process.poll() is None:process.terminate()
            try:process.wait(15)
            except subprocess.TimeoutExpired:process.terminate();process.wait(5)
        children.clear()
    try:
        cid,local,unused_xml=seed_artifact(client)
        revision=client.get(f'/api/cases/{cid}/revisions/{local["revision_id"]}').json()
        response=client.post(f'/api/cases/{cid}/revisions/{local["revision_id"]}/r3-artifacts',json=dict(idempotency_key=str(uuid4()),expected_revision_checksum=revision['checksum'],sender_id='SYNTH-SENDER',receiver_id='SYNTH-RECEIVER',purpose='rzn_test',scenario='initial',reason='Synthetic one-engine recovery artifact'))
        assert response.status_code==200,response.text
        artifact=response.json();xml=client.get(artifact['download_url']).content
        assert artifact['locally_valid']
        source=root/'source';unknown=str(uuid4());sending=str(uuid4())
        source_ports=ports()
        seeded=probe('prepare',root=str(source),xml=base64.b64encode(xml).decode(),unknown=unknown,sending=sending,ports=source_ports)
        monkeypatch.setenv('PV_AS2_CONFIG',str(source/'config.json'));cfg=configuration()
        assert cfg['_runtime']['outgoing_disabled']
        with SessionLocal() as db:
            uid=db.query(m.User).filter_by(login=TEST_ADMIN_LOGIN).one().id
            # Explicit synthetic uncertainty; no actual delivery is asserted.
            dispatch=m.AS2Dispatch(case_id=cid,artifact_id=artifact['id'],command_key=str(uuid4()),command_hash='1'*64,contour='rzn_test',recipient=cfg['b']['as2_id'],config_version=cfg['version'],config_hash=config_hash(cfg),config_json=dumps(public(cfg)),author_id=uid,reason='Synthetic unknown handoff, no real send',state='uncertain')
            db.add(dispatch);db.flush();did=dispatch.id
            db.add(m.AS2Attempt(id=unknown,dispatch_id=did,number=1,state='unknown',engine_id=seeded['engine_id'],message_id=unknown+'@synthetic.invalid',send_count=1));db.commit()
            for event in seeded['events']:as2_queue.ingest(db,seeded['engine_id'],event)
        response=client.post(f'/api/cases/{cid}/r3-artifacts/{artifact["id"]}/operations',json=dict(config_version=cfg['version'],expected_xml_sha256=artifact['xml_sha256'],reason='Synthetic recovery operational history'))
        assert response.status_code==200,response.text
        op_url=f'/api/cases/{cid}/operations/{response.json()["id"]}'
        write(client,op_url,'decide')
        row=write(client,op_url,'submitted',submitted_at='2026-12-02T10:00:00+03:00',reference_number='SYNTHETIC-RECOVERY-ONLY')
        source_key=next(k for k in row['sources'] if k.startswith('manual:'))
        response=client.post(op_url+'/publication',json=dict(expected_version=row['version'],source_key=source_key,status='not_confirmed',source='Synthetic inspection fixture',reason='No publication asserted by this rehearsal'))
        assert response.status_code==200,response.text
        publication_id=response.json()['publications'][0]['id']
        policy=dict(expected_number=0,autopublish='unknown',mdn_seconds=30,ack_seconds=60,publication_seconds=120,approaching_seconds=86400,certificate_days=7,health_seconds=60,reminder_seconds=60,reminder_limit=2,owner_id=uid,reason='Explicit synthetic recovery policy')
        assert client.post('/api/operations/policies/'+cfg['version'],json=policy).status_code==200
        with SessionLocal() as db:
            operations_monitor.evaluate(db)
            ack=db.query(m.AS2Event).filter_by(kind='ack').one();ack_id=ack.id
            assert ack.processing_state=='review' and ack.dispatch_id is None
            ack_body=as2_queue.evidence(ack,'payload');ack_raw=as2_queue.evidence(ack,'raw')
            incidents=[x.id for x in db.query(m.OpsIncident).all()];assert incidents
        source_database=Path(engine.url.database);source_storage=get_settings().storage_root
        original_dispatch=client.get(f'/api/cases/{cid}/as2/{did}').json()
        assert original_dispatch['state']=='requires_review' and original_dispatch['attempts'][0]['state']=='unknown'
        password=secrets.token_urlsafe(32);backup=root/'backup';secret=root/'vault/own.keys'
        engine.dispose()
        assert probe('copy',root=str(PROJECT),database=str(source_database),storage=str(source_storage),config=str(source/'config.json'),destination=str(backup),secret_output=str(secret),password=password,offline=True)['negative_checks']
        before=hashlib.sha256(source_database.read_bytes()).hexdigest()
        chosen=ports()
        while set(chosen).intersection(source_ports):chosen=ports()
        assert probe('restore',snapshot=str(backup),destination=str(restored),secret_component=str(secret),password=password,ports=chosen[:2])['recovery_complete']
        report=json.loads((restored/'restore-report.json').read_text('utf-8'))
        assert report['engine_sides']==['a'] and report['external_activation_restored'] is False
        assert len([c for c in report['certificates'] if c['validity_at_restore']=='expired'])==2
        assert not (restored/'engine-b').exists() and not (source/'engine-b').exists()
        cfg_restored=configuration(path=restored/'config.json')
        assert config_hash(cfg_restored)==config_hash(cfg)
        assert cfg_restored['b']['url']==cfg['b']['url']
        assert base_url(cfg_restored)==f'http://127.0.0.1:{chosen[0]}' and receipt_base(cfg_restored)==f'http://127.0.0.1:{chosen[1]}'
        assert 'external_activation' not in cfg_restored['_runtime']
        assert probe('activation-blocked',config=str(restored/'config.json'))['activation_blocked']
        env=os.environ.copy();env.update(DATABASE_URL='sqlite:///'+(restored/'pv1.db').as_posix(),PV_STORAGE_ROOT=str(restored/'storage'),PV_AS2_CONFIG=str(restored/'config.json'),PV_RESTORE_PATH_MAP=str(restored/'path-map.json'))
        def start_children():
            stop.unlink(missing_ok=True)
            launch('engine',ENGINE,['-m','app.as2_engine','--config',str(restored/'config.json'),'--side','a'],env)
            launch('worker',sys.executable,['-m','app.as2_worker','--stop-file',str(stop)],env)
            launch('monitor',sys.executable,['-m','app.operations_monitor','--stop-file',str(stop)],env)
            launch('web',sys.executable,['-m','uvicorn','app.main:app','--host','127.0.0.1','--port',str(chosen[2])],env)
        start_children()
        def signal_ready():
            try:
                with closing(sqlite3.connect(restored/'pv1.db')) as db:
                    rows=dict(db.execute('SELECT key,facts_json FROM tblOpsSignals'))
                    return rows.get('worker') and json.loads(rows.get('engine-a','{}')).get('available')
            except sqlite3.Error:return False
        def engine_ready():
            try:return call('status',cfg=cfg_restored)['engine_id']==seeded['engine_id']
            except Exception:return False
        until(engine_ready);until(signal_ready)
        with httpx.Client(base_url=f'http://127.0.0.1:{chosen[2]}',timeout=4) as web:
            def web_ready():
                try:return web.get('/login').status_code==200
                except httpx.TransportError:return False
            until(web_ready)
            assert web.post('/login',data=dict(login=TEST_ADMIN_LOGIN,password=TEST_ADMIN_PASSWORD,next_url='/')).status_code==303
            assert web.get(artifact['download_url']).content==xml
            assert web.get(f'/api/as2/unmatched/{ack_id}/raw').content==ack_raw
            assert web.get(f'/api/as2/unmatched/{ack_id}/payload').content==ack_body
            assert web.get(f'/api/cases/{cid}/revisions/{local["revision_id"]}').json()['checksum']==revision['checksum']
            saved=web.get(op_url).json();assert saved['publications'][0]['id']==publication_id and saved['publications'][0]['status']=='not_confirmed'
            assert any(a['kind']=='manual_submitted' for a in saved['actions'])
            recovered_dispatch=web.get(f'/api/cases/{cid}/as2/{did}').json()
            assert recovered_dispatch['state']==original_dispatch['state']
            assert recovered_dispatch['attempts'][0]['state']=='unknown' and recovered_dispatch['attempts'][0]['send_count']==1
            assert 'Ответ получен, требуется разбор' in web.get('/as2').text
            with closing(sqlite3.connect(restored/'pv1.db')) as db:
                original=Path(db.execute('SELECT storage_path FROM tblIcsrExportArtifacts WHERE id=?',(artifact['id'],)).fetchone()[0])
                assert db.execute('PRAGMA foreign_key_check').fetchall()==[]
                assert set(incidents)<=set(x[0] for x in db.execute('SELECT id FROM tblOpsIncidents'))
            copied=restored/'storage'/original.relative_to(source_storage);assert original.is_file()
            held=copied.with_suffix('.held');assert not held.exists()
            assert copied.resolve().is_relative_to((restored/'storage').resolve())
            copied.rename(held)
            try:assert web.get(artifact['download_url']).status_code==409
            finally:held.rename(copied)
        for cycle in range(2):
            assert call('status',cfg=cfg_restored)['outgoing_disabled']
            try:call('send',dict(request_id=str(uuid4()),kind='icsr',config_version=cfg['version'],payload='c3ludGhldGlj'),cfg=cfg_restored)
            except ValueError:pass
            else:raise AssertionError('Direct control send escaped recovery fence')
            with closing(sqlite3.connect(restored/'engine-a/engine.db')) as db:
                rows=db.execute('SELECT id,kind,state,tries FROM outbound').fetchall()
                assert len(rows)==5
                assert {(kind,state,tries) for key,kind,state,tries in rows if key not in (unknown,sending)}=={('icsr','pending',0),('mdn','pending',0),('ack','pending',0)}
                assert all(state=='unknown' and tries==1 for key,kind,state,tries in rows if key in (unknown,sending))
                assert db.execute("SELECT value FROM meta WHERE key='synthetic_wal'").fetchone()[0]=='committed WAL retained'
            if cycle==0:
                stop_children()
                # A new valid own key/certificate and new version cannot clear recovery.
                assert probe('rotate-fenced',config=str(restored/'config.json'))['rotated_with_recovery_fence']
                cfg_restored=configuration(path=restored/'config.json')
                assert probe('activation-blocked',config=str(restored/'config.json'))['activation_blocked']
                start_children();until(engine_ready);until(signal_ready)
        assert hashlib.sha256(source_database.read_bytes()).hexdigest()==before
        assert not audit.exists(),'A child attempted external networking'
        print('RZN_RECOVERY_PROOF: '+str(restored))
    finally:
        stop_children();undo()
