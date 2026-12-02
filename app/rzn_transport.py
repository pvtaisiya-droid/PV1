"""Prepared RZN test transport. No network I/O; no regional ACK interpretation."""
from datetime import datetime, timezone
from pathlib import Path
import hashlib
import ssl
from urllib.parse import urlsplit

RZN_URL = 'http://test-as2.roszdravnadzor.ru/as2'
RZN_ID = 'AS2RZNTEST'
RZN_PIN = '319f9a7997d46ccbaca4d4f0a73f3e0eb5d45967aceef8c8dc173ee771cc47fd'


def loopback_base(value):
    u = urlsplit(value or '')
    if (u.scheme != 'http' or u.hostname != '127.0.0.1' or not u.port
            or u.username or u.password or u.query or u.fragment or u.path):
        raise ValueError('Управление и внутренний приёмник должны иметь разные явные адреса http://127.0.0.1:порт без пути.')
    return value


def public_endpoint(value, path=None):
    if any(ord(c)<32 for c in value or ''):raise ValueError('Управляющие символы в адресе запрещены.')
    u = urlsplit(value or '')
    if (u.scheme not in ('http', 'https') or not u.hostname or u.username or u.password
            or u.query or u.fragment or (path and u.path != path)):
        raise ValueError('Некорректный адрес приёма AS2/MDN.')


def validate(cfg):
    if cfg['contour'] == 'rzn_prod':
        if cfg.get('enabled'):raise ValueError('Продуктивный контур РЗН отключён.')
        return
    b = cfg['b']
    if b['as2_id'] != RZN_ID or b['url'] != RZN_URL or b['fingerprint'] != RZN_PIN:
        raise ValueError('Адрес, AS2 ID или закреплённый сертификат тестового РЗН не соответствуют подтверждённому профилю.')
    own_id=cfg['a'].get('as2_id')
    if own_id and (own_id==b['as2_id'] or any(ord(c)<32 for c in own_id)):
        raise ValueError('Наш AS2 ID должен отличаться от адресата и не содержать управляющих символов.')
    if any(b.get(k) for k in ('key_file','password_file','token_file')):
        raise ValueError('Внешний получатель не является нашим движком; его закрытого ключа нет.')
    loopback_base(cfg['control_url']);loopback_base(cfg['receipt_bind'])
    if cfg['control_url'] == cfg['receipt_bind']:raise ValueError('Управление необходимо отделить от приёма ответов.')
    alg = cfg['algorithms']
    if (alg.get('signature') != 'sha1' or alg.get('encryption') not in ('tripledes_192_cbc','aes_256_cbc')
            or alg.get('key_encryption') != 'rsaes_pkcs1v15' or cfg.get('mdn_digest') not in ('sha1','sha256')):
        raise ValueError('Неподдержанный набор алгоритмов rzn_test.')
    if cfg.get('ack_profile') != 'unconfirmed':raise ValueError('Формат ACK РЗН не подтверждён; локальный JSON запрещён.')
    if cfg.get('transfer_encoding')!='base64':raise ValueError('Внешний профиль использует явное MIME-кодирование Base64.')
    for party in ('a','b'):
        for field in ('url','mdn_url'):
            if cfg[party].get(field):public_endpoint(cfg[party][field], ('/as2' if field == 'url' else '/mdn') if party=='a' else None)
    callbacks = cfg.get('allowed_mdn_callbacks', [])
    for value in callbacks:public_endpoint(value)
    if b.get('mdn_url') and b['mdn_url'] not in callbacks:raise ValueError('Адрес MDN партнёра должен быть явно разрешён.')
    if not 1 <= cfg['http_timeout'] <= 60 or cfg['max_connect_attempts'] != 1:
        raise ValueError('rzn_test требует ограниченного ожидания и одной HTTP-попытки без автоматического повтора.')
    for field in ('mdn_wait_seconds','ack_wait_seconds'):
        if cfg.get(field) is not None and (not isinstance(cfg[field],int) or cfg[field] <= 0):
            raise ValueError('Порог ожидания должен быть положительным числом секунд.')


def certificate_info(party, now=None, *, archive=False):
    """Standard-library DER pin and validity checks, also usable in the web venv.

    Engine additionally verifies key, self-signature/chain and private-key match.
    """
    path = Path(party['cert_file'])
    raw = path.read_text('ascii')
    fingerprint = hashlib.sha256(ssl.PEM_cert_to_DER_cert(raw)).hexdigest()
    if fingerprint != party['fingerprint']:raise ValueError('Отпечаток сертификата не совпадает с закреплённым.')
    details = ssl._ssl._test_decode_cert(str(path))
    start = datetime.fromtimestamp(ssl.cert_time_to_seconds(details['notBefore']),timezone.utc)
    end = datetime.fromtimestamp(ssl.cert_time_to_seconds(details['notAfter']),timezone.utc)
    now = now or datetime.now(timezone.utc)
    if not archive and not start <= now <= end:raise ValueError('Сертификат истёк или ещё не действует.')
    return dict(fingerprint=fingerprint,not_before=start.isoformat(),not_after=end.isoformat())


def readiness(cfg, *, activation=True, now=None):
    if cfg['contour'] == 'local_stand':
        return ['Передача отключена после восстановления.'] if cfg.get('_runtime',{}).get('outgoing_disabled') else []
    if cfg['contour'] == 'rzn_prod':return ['Продуктивный контур РЗН отключён.']
    problems=[]
    required = {'as2_id':'AS2 ID нашей организации','url':'наш внешний адрес приёма AS2',
        'mdn_url':'наш внешний адрес приёма MDN','cert_file':'наш публичный сертификат',
        'fingerprint':'отпечаток нашего сертификата','key_file':'защищённый файл нашего закрытого ключа',
        'password_file':'защищённый файл пароля ключа','token_file':'защищённый файл токена локального управления'}
    for key,label in required.items():
        if not cfg['a'].get(key):problems.append('Не задан: '+label+'.')
        elif key.endswith('_file') and not Path(cfg['a'][key]).is_file():problems.append('Отсутствует: '+label+'.')
    for key,label in {'xml_sender_id':'XML Sender ID','xml_receiver_id':'XML Receiver ID',
                      'ca_file':'цепочка доверия нашего сертификата','mdn_wait_seconds':'порог ожидания MDN',
                      'ack_wait_seconds':'порог ожидания ACK','wait_policy_basis':'основание порогов ожидания'}.items():
        if not cfg.get(key):problems.append('Не задан: '+label+'.')
    if not cfg['b'].get('mdn_url'):problems.append('Не подтверждён адрес возврата MDN на ACK партнёра.')
    for side in ('a','b'):
        if cfg[side].get('cert_file') and cfg[side].get('fingerprint'):
            try:certificate_info(cfg[side],now)
            except Exception as exc:
                problems.append(('Наш сертификат: ' if side=='a' else 'Сертификат РЗН: ')+(str(exc) if isinstance(exc,ValueError) else 'файл недоступен или не читается.'))
    runtime=cfg.get('_runtime',{})
    if runtime.get('outgoing_disabled'):problems.append('Передача отключена после восстановления/решением владельца.')
    if activation:
        from app.as2_settings import config_hash
        record=runtime.get('external_activation',{})
        if (not cfg.get('enabled') or record.get('config_hash')!=config_hash(cfg)
                or record.get('version')!=cfg['version'] or not record.get('author') or not record.get('reason')):
            problems.append('Внешний тестовый обмен не активирован отдельной командой владельца.')
    return problems


def require_send(cfg):
    problems=readiness(cfg)
    if problems:raise ValueError('Отправка заблокирована: '+' '.join(problems))


def verify_pinned_partner(cfg, *, archive=False):
    """Exact pin first, then RSA self-signature verification by cryptography.

    cryptography verify_directly_issued_by rejects legacy SHA1 on this runtime;
    its supported RSA verification API verifies the original signed bytes instead.
    No custom cryptographic primitive is implemented here.
    """
    from cryptography import x509
    from cryptography.hazmat.primitives.asymmetric import padding,rsa
    certificate_info(cfg['b'],archive=archive)
    if cfg['b']['fingerprint'] != RZN_PIN:raise ValueError('rzn_pin_mismatch')
    cert=x509.load_pem_x509_certificate(Path(cfg['b']['cert_file']).read_bytes())
    if cert.subject != cert.issuer or not isinstance(cert.public_key(),rsa.RSAPublicKey) or cert.public_key().key_size < 2048:
        raise ValueError('rzn_certificate_key_or_issuer_invalid')
    cert.public_key().verify(cert.signature,cert.tbs_certificate_bytes,padding.PKCS1v15(),cert.signature_hash_algorithm)
    return cert


def verify_own_self_signed(cfg, *, archive=False):
    """An explicit single-certificate trust anchor for our RZN test identity only.

    Return None for the existing CA-issued mode. Never accept an arbitrary
    self-signed leaf: ca_file and the configured leaf pin must identify it exactly.
    """
    if cfg.get('contour') != 'rzn_test':
        return None
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    cert = x509.load_pem_x509_certificate(Path(cfg['a']['cert_file']).read_bytes())
    anchors = x509.load_pem_x509_certificates(Path(cfg['ca_file']).read_bytes())
    if len(anchors) != 1 or anchors[0].fingerprint(hashes.SHA256()) != cert.fingerprint(hashes.SHA256()):
        return None
    certificate_info(cfg['a'], archive=archive)
    if cert.subject != cert.issuer or not isinstance(cert.public_key(), rsa.RSAPublicKey) or cert.public_key().key_size < 2048:
        raise ValueError('own_self_signed_identity_invalid')
    if cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca:
        raise ValueError('own_self_signed_must_be_leaf')
    usage = cert.extensions.get_extension_for_class(x509.KeyUsage).value
    if not usage.digital_signature or not usage.key_encipherment or usage.key_cert_sign or usage.crl_sign:
        raise ValueError('own_self_signed_key_usage_invalid')
    cert.verify_directly_issued_by(cert)
    raw = Path(cfg['a']['key_file']).read_bytes()
    embedded = x509.load_pem_x509_certificate(raw)
    key = serialization.load_pem_private_key(raw, password=Path(cfg['a']['password_file']).read_text('ascii').strip().encode())
    if (embedded.fingerprint(hashes.SHA256()) != cert.fingerprint(hashes.SHA256()) or
            not isinstance(key, rsa.RSAPrivateKey) or key.public_key().public_numbers() != cert.public_key().public_numbers()):
        raise ValueError('own_self_signed_key_certificate_mismatch')
    return cert
