"""Engine-interpreter helper. Synthetic own keys, real public pin, no network sends."""
from copy import deepcopy
from datetime import datetime,timedelta,timezone
import base64
import json
from pathlib import Path
import secrets
import shutil
import socket
import sqlite3
import sys
import time
from uuid import uuid4
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))


def prepare(args):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes,serialization as s
    from cryptography.hazmat.primitives.asymmetric import rsa
    from app.as2_settings import digest,dumps,config_hash
    from app.as2_archive import inspect_archive
    from app.as2_engine import Engine,database
    from tools.integration_snapshot import protect
    root=Path(args['root']);protect(root);project=Path(__file__).resolve().parents[1]
    template=json.loads((project/'config/rzn-test.example.json').read_text('utf-8'))['versions'][0]
    shutil.copy2(project/'config/certificates/rzn-test-2026-2027.pem',root/'partner.pem')
    (root/'control.token').write_text(secrets.token_urlsafe(48),'ascii')
    configs=[];now=datetime.now(timezone.utc)
    for label,expired in (('rzn-synthetic-1',False),('rzn-synthetic-expired',True)):
        cfg=deepcopy(template);folder=root/label;folder.mkdir()
        ca_key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
        name=x509.Name([x509.NameAttribute(x509.oid.NameOID.COMMON_NAME,'SYNTHETIC OWN CA '+label)])
        start=now-timedelta(days=90);end=now+timedelta(days=-30 if expired else 30)
        ca=x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(ca_key.public_key()).serial_number(x509.random_serial_number()).not_valid_before(start).not_valid_after(end).add_extension(x509.BasicConstraints(ca=True,path_length=0),True).add_extension(x509.KeyUsage(False,False,False,False,False,True,True,False,False),True).sign(ca_key,hashes.SHA256())
        key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
        leaf=x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(x509.oid.NameOID.COMMON_NAME,'SYNTHETIC OWN A')])).issuer_name(name).public_key(key.public_key()).serial_number(x509.random_serial_number()).not_valid_before(start+timedelta(days=1)).not_valid_after(end-timedelta(days=1)).add_extension(x509.BasicConstraints(ca=False,path_length=None),True).add_extension(x509.KeyUsage(True,False,True,False,False,False,False,False,False),True).sign(ca_key,hashes.SHA256())
        password=secrets.token_urlsafe(32)
        for filename,content in [('ca.pem',ca.public_bytes(s.Encoding.PEM)),('a.cer',leaf.public_bytes(s.Encoding.PEM)),('a.key',key.private_bytes(s.Encoding.PEM,s.PrivateFormat.PKCS8,s.BestAvailableEncryption(password.encode()))+leaf.public_bytes(s.Encoding.PEM)),('a.pass',password.encode())]:
            (folder/filename).write_bytes(content)
        control,receipt,callback=args['ports']
        cfg.update(version=label,enabled=True,control_url=f'http://127.0.0.1:{control}',receipt_bind=f'http://127.0.0.1:{receipt}',ca_file=str(folder/'ca.pem'),xml_sender_id='SYNTH-SENDER',xml_receiver_id='SYNTH-RECEIVER',mdn_wait_seconds=30,ack_wait_seconds=60,wait_policy_basis='Synthetic recovery fixture only')
        cfg['a']=dict(as2_id='SYNTHETIC-OWN-A',url=f'http://127.0.0.1:{receipt}/as2',mdn_url=f'http://127.0.0.1:{receipt}/mdn',cert_file=str(folder/'a.cer'),fingerprint=leaf.fingerprint(hashes.SHA256()).hex(),key_file=str(folder/'a.key'),password_file=str(folder/'a.pass'),token_file=str(root/'control.token'))
        cfg['b']['cert_file']=str(root/'partner.pem');cfg['b']['mdn_url']=f'http://127.0.0.1:{callback}/mdn';cfg['allowed_mdn_callbacks']=[cfg['b']['mdn_url']]
        configs.append(cfg)
    cfg=configs[0]
    data=dict(schema='pv1-as2-profile-2',active=cfg['version'],versions=configs,runtime=dict(outgoing_disabled=True,
        external_activation=dict(version=cfg['version'],config_hash=config_hash(cfg),author='synthetic-history',reason='Historical fixture only, no activation command executed')))
    path=root/'config.json';path.write_text(dumps(data),'utf-8')
    engine=Engine(path,'a')
    assert len([r for r in inspect_archive(configs[1]) if r['validity_at_restore']=='expired'])==2
    try:engine.identities(configs[1])
    except ValueError as exc:assert str(exc)=='certificate_expired_or_not_yet_valid'
    else:raise AssertionError('Expired certificate accepted by live transport')
    xml=base64.b64decode(args['xml']);unknown=args['unknown'];sending=args['sending']
    with database(engine.db_path) as db:
        for key,kind,state,tries in [(unknown,'icsr','unknown',1),(sending,'icsr','sending',1),(str(uuid4()),'icsr','pending',0),(str(uuid4()),'mdn','pending',0),(str(uuid4()),'ack','pending',0)]:
            db.execute('INSERT INTO outbound(id,config_version,config_hash,kind,message_id,payload_sha,headers,wire,mic,digest_alg,destination,state,tries,next_at,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (key,cfg['version'],config_hash(cfg),kind,key+'@synthetic.invalid',digest(xml),'{}',b'synthetic unsent wire',None,'sha1',cfg['b']['url'],state,tries,0,time.time(),time.time()))
        engine.event(db,'synthetic-transport',dict(kind='transport',request_id=unknown,message_id=unknown+'@synthetic.invalid',config_version=cfg['version'],config_hash=config_hash(cfg),state='unknown',reason='synthetic_recovery_scenario',try_number=1))
        engine.event(db,'synthetic-mdn',dict(kind='mdn',request_id=unknown,config_version=cfg['version'],trusted=False,state='review',reason='synthetic_unverified_evidence'),b'synthetic raw MDN')
        engine.event(db,'synthetic-ack',dict(kind='ack',config_version=cfg['version'],trusted=False,state='review',reason='synthetic_unverified_evidence'),b'synthetic raw ACK',b'unknown application ACK: synthetic fixture')
    engine.hold(unknown)
    events=[];after=0
    while batch:=engine.events(after):events.extend(batch);after=batch[-1]['seq']
    return dict(engine_id=engine.id,events=events,expired_archive_checked=True)


def copy_and_negatives(args):
    from tools.integration_snapshot import create,restore,verify,encrypt,decrypt
    from tools.backup_snapshot import digest,write_json
    from app.local_runtime import FileGuard
    from app.as2_settings import configuration
    root=Path(args['config']).parent;destination=Path(args['destination']);password=args['password']
    with FileGuard(root/'runtime.lock'):
        try:create(**args)
        except OSError:pass
        else:raise AssertionError('Active runtime was copied')
    # Keep a committed WAL page while the coordinated SQLite backup is made.
    with sqlite3.connect(root/'engine-a/engine.db') as db:
        db.execute('PRAGMA journal_mode=WAL');db.execute('BEGIN IMMEDIATE')
        try:create(**args)
        except sqlite3.OperationalError:pass
        else:raise AssertionError('Active SQLite writer was copied')
        db.rollback();assert not destination.exists()
        db.execute("INSERT INTO meta VALUES ('synthetic_wal','committed WAL retained')");db.commit()
        assert Path(str(root/'engine-a/engine.db')+'-wal').is_file()
        manifest=create(**args)
    assert manifest['format']=='pv1-integration-backup-2' and list(manifest['engines'])==['a']
    assert not (destination/'engines/b.db').exists()
    with sqlite3.connect(destination/'engines/a.db') as db:assert db.execute("SELECT value FROM meta WHERE key='synthetic_wal'").fetchone()[0]=='committed WAL retained'
    source=destination/'pv1/source'
    for name in ('app/rzn_transport.py','tools/rzn_test.py','config/rzn-test.example.json','config/certificates/rzn-test-2026-2027.pem','config/certificates/rzn-test-2026-2027.source.json','tools/as2-requirements.lock.txt'):
        assert (source/name).is_file(),name
    for p in (destination/'public').iterdir():assert b'PRIVATE KEY' not in p.read_bytes()
    secret=Path(args['secret_output']);slots=decrypt(secret.read_bytes(),password)['files']
    assert len(slots)==6 and all('-a-' in k for k in slots)
    badroot=destination.parent/'negative';badroot.mkdir()
    try:restore(destination,badroot/'wrong-password',secret,'wrong synthetic recovery password',args_ports:=(18951,18952))
    except Exception:pass
    else:raise AssertionError('Wrong passphrase accepted')
    assert not (badroot/'wrong-password').exists()
    # One damaged file, restored immediately in this disposable backup for the valid rehearsal.
    target=destination/'public/0-b.pem';original=target.read_bytes();target.write_bytes(original+b'corrupted')
    try:
        try:verify(destination)
        except ValueError:pass
        else:raise AssertionError('Damaged archive verified')
    finally:target.write_bytes(original)
    saved_manifest=(destination/'manifest.json').read_bytes()
    changed=json.loads(saved_manifest);changed['engines']['a']['engine_id']='incorrect-engine-id';write_json(destination/'manifest.json',changed)
    try:
        try:verify(destination)
        except ValueError:pass
        else:raise AssertionError('Inconsistent engine manifest verified')
    finally:(destination/'manifest.json').write_bytes(saved_manifest)
    # Mismatched own key is tested through actual restore, not by weakening the pin.
    altered=badroot/'altered';shutil.copytree(destination,altered)
    slots['0-a-key_file']=slots['1-a-key_file'];slots['0-a-password_file']=slots['1-a-password_file']
    encrypted=badroot/'altered.keys';encrypted.write_bytes(encrypt(dict(files=slots),password,manifest['format']))
    changed=json.loads((altered/'manifest.json').read_text('utf-8'));changed['secret_component']['sha256']=digest(encrypted);write_json(altered/'manifest.json',changed)
    try:restore(altered,badroot/'wrong-key',encrypted,password,args_ports)
    except ValueError:pass
    else:raise AssertionError('Mismatched private key restored')
    assert not (badroot/'wrong-key/restore-report.json').exists()
    verify(destination)
    return dict(backup_verified=True,negative_checks=True,wal_verified=True)


def main():
    assert getattr(socket,'pv1_recovery_guard',False),'Test network guard is required'
    command=sys.argv[1];args=json.loads(sys.stdin.read())
    if command=='prepare':result=prepare(args)
    elif command=='copy':result=copy_and_negatives(args)
    elif command=='restore':
        from tools.integration_snapshot import restore
        result=restore(**args)
    elif command=='activation-blocked':
        from tools.rzn_test import activate
        try:activate(Path(args['config']),'synthetic-owner','Recovery must stay disabled')
        except ValueError:result=dict(activation_blocked=True)
        else:raise AssertionError('Recovery activation allowed')
    elif command=='rotate-fenced':
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes,serialization as s
        from cryptography.hazmat.primitives.asymmetric import rsa
        from app.as2_archive import inspect_archive
        path=Path(args['config']);data=json.loads(path.read_text('utf-8'));cfg=deepcopy(data['versions'][0])
        cfg['version']='rzn-synthetic-recovery-new';folder=path.parent/'keys'/'new-own';folder.mkdir()
        now=datetime.now(timezone.utc);ca_key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
        name=x509.Name([x509.NameAttribute(x509.oid.NameOID.COMMON_NAME,'SYNTHETIC OWN replacement CA')])
        ca=x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(ca_key.public_key()).serial_number(x509.random_serial_number()).not_valid_before(now-timedelta(days=1)).not_valid_after(now+timedelta(days=30)).add_extension(x509.BasicConstraints(ca=True,path_length=0),True).add_extension(x509.KeyUsage(False,False,False,False,False,True,True,False,False),True).sign(ca_key,hashes.SHA256())
        key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
        leaf=x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(x509.oid.NameOID.COMMON_NAME,'SYNTHETIC OWN replacement A')])).issuer_name(name).public_key(key.public_key()).serial_number(x509.random_serial_number()).not_valid_before(now-timedelta(days=1)).not_valid_after(now+timedelta(days=29)).add_extension(x509.BasicConstraints(ca=False,path_length=None),True).add_extension(x509.KeyUsage(True,False,True,False,False,False,False,False,False),True).sign(ca_key,hashes.SHA256())
        password=secrets.token_urlsafe(32)
        cfg['ca_file']=str(folder/'ca.pem');Path(cfg['ca_file']).write_bytes(ca.public_bytes(s.Encoding.PEM))
        for field,suffix,content in [('cert_file','.cer',leaf.public_bytes(s.Encoding.PEM)),('key_file','.key',key.private_bytes(s.Encoding.PEM,s.PrivateFormat.PKCS8,s.BestAvailableEncryption(password.encode()))+leaf.public_bytes(s.Encoding.PEM)),('password_file','.pass',password.encode())]:
            cfg['a'][field]=str(folder/('a'+suffix));Path(cfg['a'][field]).write_bytes(content)
        cfg['a']['fingerprint']=leaf.fingerprint(hashes.SHA256()).hex()
        assert all(r['validity_at_restore']=='current' for r in inspect_archive(cfg))
        assert data['runtime']['outgoing_disabled']
        data['versions'].append(cfg);data['active']=cfg['version'];path.write_text(json.dumps(data),'utf-8')
        result=dict(rotated_with_recovery_fence=True)
    else:raise ValueError('Unknown test command')
    print(json.dumps(result))


if __name__=='__main__':main()
