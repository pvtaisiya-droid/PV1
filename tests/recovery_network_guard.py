"""Test-only sitecustomize: reject non-loopback DNS and sockets before network I/O."""
import os
from pathlib import Path
import socket


def install():
    originals=(socket.getaddrinfo,socket.socket.connect,socket.socket.connect_ex)
    def check(address):
        host=address[0] if isinstance(address,tuple) else address
        if host not in ('127.0.0.1','::1','localhost',None):
            path=os.environ.get('PV_TEST_NETWORK_AUDIT')
            if path:
                with Path(path).open('a',encoding='utf-8') as stream:stream.write('non_loopback_blocked\n')
            raise OSError('Recovery test forbids non-loopback networking')
    def resolve(host,*args,**kwargs):check(host);return originals[0](host,*args,**kwargs)
    def connect(sock,address):check(address);return originals[1](sock,address)
    def connect_ex(sock,address):check(address);return originals[2](sock,address)
    socket.getaddrinfo=resolve;socket.socket.connect=connect;socket.socket.connect_ex=connect_ex
    socket.pv1_recovery_guard=True
    def undo():socket.getaddrinfo,socket.socket.connect,socket.socket.connect_ex=originals
    return undo


if __name__=='sitecustomize':install()
