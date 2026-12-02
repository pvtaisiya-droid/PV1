"""Offline profile preparation/check/explicit activation; never sends a message."""
import argparse
from datetime import datetime,timezone
import json
from pathlib import Path
import secrets
import shutil
import sys

PROJECT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(PROJECT))
from app.as2_settings import configuration,config_hash
from app.rzn_transport import readiness,verify_pinned_partner
from tools.as2_stand import atomic_json


def prepare(root):
    from tools.integration_snapshot import protect
    protect(root)
    certs=root/'certificates';certs.mkdir()
    shutil.copy2(PROJECT/'config/certificates/rzn-test-2026-2027.pem',certs)
    data=json.loads((PROJECT/'config/rzn-test.example.json').read_text('utf-8'))
    token=root/'control.token';token.write_text(secrets.token_urlsafe(48),'ascii')
    data['versions'][0]['a']['token_file']='control.token'
    atomic_json(root/'config.json',data)


def activate(path,author,reason):
    from app.local_runtime import FileGuard
    if not author or not reason or len(reason)<10:raise ValueError('Нужны ответственный и конкретное основание включения.')
    # Activation cannot race a live engine or bypass the independent recovery fence.
    with FileGuard(path.parent/'runtime.lock',exclusive=True):
        cfg=configuration(path=path)
        if cfg['contour']!='rzn_test':raise ValueError('Команда предназначена только для rzn_test.')
        missing=readiness(cfg,activation=False)
        if missing:raise ValueError(' '.join(missing))
        from app.as2_engine import Engine
        verifier=Engine.__new__(Engine);verifier.side='a';verifier.other='b'
        verifier.identities(cfg)
        data=json.loads(path.read_text('utf-8'))
        next(c for c in data['versions'] if c['version']==cfg['version'])['enabled']=True
        data.setdefault('runtime',{})['external_activation']=dict(version=cfg['version'],config_hash=config_hash(cfg),
            author=author,reason=reason,at=datetime.now(timezone.utc).isoformat())
        atomic_json(path,data)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=('prepare','check','activate'))
    parser.add_argument('--root',required=True,type=Path)
    parser.add_argument('--author');parser.add_argument('--reason')
    args=parser.parse_args();root=args.root.resolve();path=root/'config.json'
    if args.action=='prepare':prepare(root)
    if args.action=='activate':activate(path,args.author,args.reason)
    cfg=configuration(path=path)
    verify_pinned_partner(cfg)
    print('Контур:',cfg['contour'],'Версия:',cfg['version'])
    print('Получатель:',cfg['b']['as2_id'],cfg['b']['url'])
    print('Публичный сертификат: DER SHA-256 и RSA-подпись проверены.')
    missing=readiness(cfg)
    print('Отправка: ЗАБЛОКИРОВАНА' if missing else 'Отправка: явно разрешена владельцем')
    for item in missing:print('- '+item)


if __name__=='__main__':main()
