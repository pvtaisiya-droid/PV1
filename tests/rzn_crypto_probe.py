"""Bounded real loopback exchange, using synthetic keys, never the RZN endpoint.

Run with the pinned engine interpreter. Patched constants live only in this test
process; no production bypass/environment option exists.
"""
import base64
from copy import deepcopy
from datetime import datetime,timedelta,timezone
from email import message_from_bytes
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import json
from pathlib import Path
import socket
import sys
import threading
import time
from urllib.request import Request,build_opener,ProxyHandler
from urllib.error import HTTPError
from urllib.parse import urlsplit
from uuid import uuid4
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from tools.as2_stand import prepare,atomic_json
from app.as2_settings import configuration,config_hash,digest
from app import rzn_transport as policy
from app.as2_engine import Engine,database,_serve
from app.as2_adapter import call,submit,NoRedirect
from pyas2lib.as2 import Organization,Partner,Message,Mdn
from cryptography import x509
from cryptography.hazmat.primitives import hashes,serialization as s
from cryptography.hazmat.primitives.asymmetric import rsa
from asn1crypto import cms


def ports():
    sockets=[socket.socket() for _ in range(3)]
    try:
        for sock in sockets:sock.bind(('127.0.0.1',0))
        return [sock.getsockname()[1] for sock in sockets]
    finally:
        for sock in sockets:sock.close()


def wire(msg):return ''.join(k+': '+v+'\r\n' for k,v in msg.headers.items()).encode()+b'\r\n'+msg.content


def until(check):
    end=time.monotonic()+15
    while time.monotonic()<end:
        value=check()
        if value:return value
        time.sleep(.05)
    raise AssertionError('Bounded loopback wait expired')


def main(root):
    root.mkdir();local=root/'local';prepare(local)
    cfg_local=configuration(path=local/'config.json')
    assert cfg_local['algorithms']['signature']=='sha256'
    assert cfg_local['algorithms']['encryption']=='aes_256_cbc'
    expected={k:cfg_local[k] for k in ('version','contour','xml_sender_id','xml_receiver_id','algorithms','http_timeout','max_connect_attempts','mdn_wait_seconds','ack_wait_seconds','ack_profile')}
    for side in ('a','b'):expected[side]={k:cfg_local[side][k] for k in ('as2_id','url','mdn_url','fingerprint')}
    assert config_hash(cfg_local)==digest(json.dumps(expected,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode())
    cport,rport,bport=ports();base=f'http://127.0.0.1:{bport}'
    cfg=json.loads((Path(__file__).resolve().parents[1]/'config/rzn-test.example.json').read_text('utf-8'))['versions'][0]
    cfg['a']=deepcopy(cfg_local['a']);cfg['a']['url']=f'http://127.0.0.1:{rport}/as2';cfg['a']['mdn_url']=f'http://127.0.0.1:{rport}/mdn'
    cfg.update(control_url=f'http://127.0.0.1:{cport}',receipt_bind=f'http://127.0.0.1:{rport}',ca_file=cfg_local['ca_file'],xml_sender_id='SYNTH-SENDER',xml_receiver_id='SYNTH-RECEIVER',mdn_wait_seconds=30,ack_wait_seconds=60,wait_policy_basis='Synthetic test only')
    key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
    name=x509.Name([x509.NameAttribute(x509.oid.NameOID.COMMON_NAME,'SYNTHETIC PARTNER NOT RZN')]);now=datetime.now(timezone.utc)
    cert=x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(123456).not_valid_before(now-timedelta(days=1)).not_valid_after(now+timedelta(days=2)).sign(key,hashes.SHA256())
    cert_file=root/'synthetic.pem';cert_file.write_bytes(cert.public_bytes(s.Encoding.PEM))
    cfg['b']=dict(as2_id='SYNTHETIC-PARTNER',url=base+'/as2',mdn_url=base+'/mdn',fingerprint=cert.fingerprint(hashes.SHA256()).hex(),cert_file=str(cert_file))
    cfg['allowed_mdn_callbacks']=[base+'/mdn']
    policy.RZN_URL=cfg['b']['url'];policy.RZN_ID=cfg['b']['as2_id'];policy.RZN_PIN=cfg['b']['fingerprint']
    path=root/'config.json';data=dict(schema='pv1-as2-profile-2',active=cfg['version'],versions=[cfg],runtime={})
    atomic_json(path,data)
    assert policy.readiness(configuration(path=path))==['Внешний тестовый обмен не активирован отдельной командой владельца.']
    a=Engine(path,'a')
    try:Engine(path,'b')
    except ValueError:pass
    else:raise AssertionError('External partner spawned')
    try:a.enqueue(str(uuid4()),b'blocked',a.cfg())
    except ValueError:pass
    else:raise AssertionError('Unactivated send')
    # Explicit activation is exercised only against patched synthetic loopback IDs/pin.
    from tools.rzn_test import activate
    activate(path,'synthetic-owner','Local synthetic loopback crypto acceptance')
    data=json.loads(path.read_text('utf-8'));cfg=a.cfg();assert not policy.readiness(cfg)
    passphrase=b'Synthetic-key-password-only'
    pem=key.private_bytes(s.Encoding.PEM,s.PrivateFormat.PKCS8,s.BestAvailableEncryption(passphrase))+cert.public_bytes(s.Encoding.PEM)
    org=Organization(as2_name=cfg['b']['as2_id'],sign_key=pem,sign_key_pass=passphrase.decode(),decrypt_key=pem,decrypt_key_pass=passphrase.decode(),mdn_url=base+'/mdn',domain='synthetic.invalid')
    partner=Partner(as2_name=cfg['a']['as2_id'],verify_cert=Path(cfg['a']['cert_file']).read_bytes(),verify_cert_ca=Path(cfg['ca_file']).read_bytes(),encrypt_cert=Path(cfg['a']['cert_file']).read_bytes(),encrypt_cert_ca=Path(cfg['ca_file']).read_bytes(),validate_certs=True,ignore_self_signed=False,sign=True,encrypt=True,digest_alg='sha1',enc_alg='tripledes_192_cbc',mdn_mode='ASYNC',mdn_digest_alg='sha1',canonicalize_as_binary=True)
    content=b'<synthetic>\nno medical information\r\nexact bytes\n</synthetic>'
    received=[];errors=[];reply=b'Unknown ACK: synthetic application bytes, no acceptance inference'
    original_opener=build_opener(ProxyHandler({}),NoRedirect())
    def request(url,payload=None,headers=None):
        assert urlsplit(url).hostname=='127.0.0.1','External request forbidden'
        return original_opener.open(Request(url,data=payload,headers=headers or {}),timeout=4)
    import app.as2_engine as engine_module
    class GuardedOpener:
        def open(self,req,**kwargs):
            assert urlsplit(req.full_url).hostname=='127.0.0.1','External request forbidden'
            return original_opener.open(req,**kwargs)
    engine_module.build_opener=lambda *args:GuardedOpener()
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_POST(self):
            try:
                body=self.rfile.read(int(self.headers['Content-Length']))
                raw=''.join(k+': '+v+'\r\n' for k,v in self.headers.items()).encode()+b'\r\n'+body
                if self.path=='/as2':
                    outer=message_from_bytes(raw)
                    assert outer['Content-Transfer-Encoding']=='base64'
                    declared=cms.ContentInfo.load(outer.get_payload(decode=True))['content']
                    assert declared['encrypted_content_info']['content_encryption_algorithm']['algorithm'].dotted=='1.2.840.113549.3.7'
                    msg=Message();status,exc,mdn=msg.parse(raw,find_org_cb=lambda _:org,find_partner_cb=lambda _:partner)
                    assert status=='processed' and not exc[0] and msg.signed and msg.encrypted and msg.digest_alg=='sha1'
                    assert msg.content==content
                    received.append((msg,mdn))
                    with request(cfg['a']['mdn_url'],mdn.content,dict(mdn.headers)) as response:assert response.status==200
                    ack=Message(sender=org,receiver=partner);ack.build(reply,content_type='application/octet-stream')
                    with request(cfg['a']['url'],ack.content,dict(ack.headers)) as response:assert response.status==200
                self.send_response(200);self.end_headers()
            except BaseException as exc:errors.append(repr(exc));self.send_response(500);self.end_headers()
    partner_server=ThreadingHTTPServer(('127.0.0.1',bport),Handler)
    threading.Thread(target=partner_server.serve_forever,daemon=True).start()
    thread=threading.Thread(target=_serve,args=(path,'a'),daemon=True);thread.start()
    def ready():
        try:return call('status',cfg=cfg)
        except Exception:return None
    try:
        until(ready)
        token=Path(cfg['a']['token_file']).read_text('ascii').strip()
        for method,path_suffix in ((None,'/control/status'),(b'{}','/control/send')):
            try:request(cfg['receipt_bind']+path_suffix,method,{'Authorization':'Bearer '+token})
            except HTTPError as exc:assert exc.code==404
            else:raise AssertionError('Control leaked through receipt listener')
        key_id=str(uuid4());submit(key_id,content,cfg)
        def evidence():
            with database(a.db_path) as db:return [(json.loads(r['metadata']),r['payload']) for r in db.execute('SELECT * FROM events')]
        until(lambda:any(m.get('kind')=='ack' and m.get('trusted') for m,p in evidence()) or errors)
        assert not errors,errors
        assert received and any(m.get('kind')=='mdn' and m.get('state')=='positive' for m,p in evidence())
        assert any(m.get('kind')=='ack' and p==reply for m,p in evidence())
        msg,mdn=received[0]
        tampered=wire(mdn).replace(b'automatic-action/MDN-sent-automatically',b'automatic-action/MDN-sent-synthetically')
        assert not a.mdn(tampered)[0]['signature_verified']
        msg.mic=base64.b64encode(b'wrong MIC');wrong=Mdn(mdn_mode='ASYNC',digest_alg='sha1',mdn_url=cfg['a']['mdn_url']);wrong.build(msg,'processed')
        result=a.mdn(wire(wrong))[0];assert result['signature_verified'] and not result['mic_verified'] and result['state']=='review'
        msg.message_id='unmatched@synthetic.invalid';unknown=Mdn(mdn_mode='ASYNC',digest_alg='sha1',mdn_url=cfg['a']['mdn_url']);unknown.build(msg,'processed')
        assert a.mdn(wire(unknown))[0]['reason']=='unknown_correlation'
        call('shutdown',{},cfg=cfg);thread.join(15);assert not thread.is_alive()
        # Recovery fence survives otherwise valid activation; no socket call is made.
        data['runtime']['outgoing_disabled']=True;atomic_json(path,data)
        assert not a.process_outbound()
        try:activate(path,'synthetic-owner','Must not clear recovery fence')
        except ValueError:pass
        else:raise AssertionError('Activation cleared recovery fence')
        with database(a.db_path) as db:
            count=db.execute("SELECT count(*) FROM outbound WHERE kind='icsr'").fetchone()[0]
            assert count==1
            late_raw=db.execute("SELECT raw FROM events WHERE json_extract(metadata,'$.kind')='ack'").fetchone()[0]
        later=deepcopy(data['versions'][0]);later['version']='synthetic-later-policy'
        later['b']['mdn_url']=f'http://127.0.0.1:{cport}/mdn';later['allowed_mdn_callbacks']=[later['b']['mdn_url']]
        later['mdn_digest']='sha256';data['versions'].append(later);data['active']=later['version'];atomic_json(path,data)
        late=a.incoming_message(bytes(late_raw))
        assert late[0]['trusted'] and late[0]['config_version']==cfg['version'] and late[1]==reply
        assert a.mdn(wire(mdn))[0]['state']=='positive'
        assert not a.process_outbound()
        print('RZN_SYNTHETIC_HTTP_SHA1_3DES_BASE64_EXACT_BYTES_MDN_ACK_CONTROL_RECOVERY_OK')
    finally:
        if thread.is_alive():
            call('shutdown',{},cfg=cfg);thread.join(15)
        partner_server.shutdown();partner_server.server_close()


if __name__=='__main__':main(Path(sys.argv[1]).resolve())
