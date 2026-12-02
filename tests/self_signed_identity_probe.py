"""One offline identity scenario; synthetic keys only, no databases or network."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import secrets
import sys

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

PROJECT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(PROJECT))
from app.rzn_transport import verify_own_self_signed, require_send
from app.as2_archive import inspect_archive
from app.as2_engine import Engine


def main(root):
    root.mkdir(parents=True,exist_ok=False)
    now=datetime.now(timezone.utc)
    password=secrets.token_urlsafe(24).encode()
    password_file=root/'password';password_file.write_bytes(password)

    def identity(name, expired=False, ca=False, signing_key=None, issuer=None):
        key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
        subject=x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,name)])
        cert=(x509.CertificateBuilder().subject_name(subject).issuer_name(issuer or subject)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now-timedelta(days=3)).not_valid_after(now+timedelta(days=-1 if expired else 3))
            .add_extension(x509.BasicConstraints(ca=ca,path_length=0 if ca else None),True)
            .add_extension(x509.KeyUsage(not ca,False,not ca,False,False,ca,ca,False,False),True)
            .sign(signing_key or key,hashes.SHA256()))
        pem=cert.public_bytes(serialization.Encoding.PEM)
        cert_file=root/(name+'.cer');cert_file.write_bytes(pem)
        key_file=root/(name+'.key');key_file.write_bytes(key.private_bytes(serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,serialization.BestAvailableEncryption(password))+pem)
        return key,cert,dict(as2_id=name,cert_file=str(cert_file),fingerprint=cert.fingerprint(hashes.SHA256()).hex(),
            key_file=str(key_file),password_file=str(password_file),mdn_url='http://127.0.0.1:1/mdn')

    cfg=json.loads((PROJECT/'config/rzn-test.example.json').read_text('utf-8'))['versions'][0]
    cfg['b']['cert_file']=str(PROJECT/'config/certificates/rzn-test-2026-2027.pem')
    _,_,cfg['a']=identity('synthetic-self-signed')
    cfg['ca_file']=cfg['a']['cert_file'];cfg['_runtime']={'outgoing_disabled':True}
    engine=Engine.__new__(Engine);engine.side='a';engine.other='b'
    engine.identities(cfg);assert verify_own_self_signed(cfg)
    assert any(r.get('private_key_matches') for r in inspect_archive(cfg))

    def reject(operation):
        try:operation()
        except Exception:return
        raise AssertionError('Invalid identity unexpectedly accepted')

    bad=deepcopy(cfg);bad['a']['fingerprint']='0'*64
    reject(lambda:engine.identities(bad));reject(lambda:inspect_archive(bad))
    wrong_key,_,_=identity('unrelated-key')
    wrong_file=root/'wrong.key';wrong_file.write_bytes(wrong_key.private_bytes(serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,serialization.BestAvailableEncryption(password))+Path(cfg['a']['cert_file']).read_bytes())
    bad=deepcopy(cfg);bad['a']['key_file']=str(wrong_file)
    reject(lambda:engine.identities(bad));reject(lambda:inspect_archive(bad))
    bad=deepcopy(cfg);bad['a']['password_file']=str(root/'wrong-password');Path(bad['a']['password_file']).write_text('incorrect')
    reject(lambda:engine.identities(bad))
    bad=deepcopy(cfg);_,_,bad['a']=identity('expired',expired=True);bad['ca_file']=bad['a']['cert_file']
    reject(lambda:engine.identities(bad))
    assert any(r['validity_at_restore']=='expired' and r.get('private_key_matches') for r in inspect_archive(bad))
    damaged=root/'damaged.cer';raw=bytearray(x509.load_pem_x509_certificate(Path(cfg['a']['cert_file']).read_bytes()).public_bytes(serialization.Encoding.DER));raw[-1]^=1
    broken=x509.load_der_x509_certificate(bytes(raw));damaged.write_bytes(broken.public_bytes(serialization.Encoding.PEM))
    bad=deepcopy(cfg);bad['a'].update(cert_file=str(damaged),fingerprint=broken.fingerprint(hashes.SHA256()).hex());bad['ca_file']=str(damaged)
    reject(lambda:engine.identities(bad));reject(lambda:inspect_archive(bad))
    # Existing CA-issued identities still pass; no rewrite of the old trust model.
    ca_key,ca,ca_info=identity('synthetic-ca',ca=True)
    _,_,cfg['a']=identity('ca-issued',signing_key=ca_key,issuer=ca.subject);cfg['ca_file']=ca_info['cert_file']
    assert verify_own_self_signed(cfg) is None
    engine.identities(cfg);inspect_archive(cfg)
    reject(lambda:require_send(cfg))
    print('SELF_SIGNED_IDENTITY_PIN_KEY_PASSWORD_SIGNATURE_EXPIRY_ARCHIVE_CA_COMPATIBILITY_OK')


if __name__=='__main__':main(Path(sys.argv[1]))
