"""Loopback to one disposable Unix socket. No external interface."""
import os,socket,socketserver,select,threading,ssl,http.client
from pathlib import Path
from offline_firefox import offline

class Relay(socketserver.BaseRequestHandler):
    def handle(self):
        try:
            with socket.socket(socket.AF_UNIX) as peer:
                peer.connect('/mnt/gate.sock')
                pair=[self.request,peer]
                while True:
                    ready=select.select(pair,[],[],40)[0]
                    if not ready:return
                    for src in ready:
                        data=src.recv(65536)
                        if not data:return
                        pair[src is pair[0]].sendall(data)
        except OSError:pass

def start(root,demo):
    assert offline()
    host='lknpd.nalog.ru'
    assert socket.gethostbyname(host)=='127.0.0.1'
    listener=socketserver.ThreadingTCPServer(('127.0.0.1',443),Relay)
    threading.Thread(target=listener.serve_forever,daemon=True).start()
    ctx=ssl.create_default_context(cafile='/public/ca.pem')
    checks=[('GET','/api/v1/user',200),('GET','/api/v1/incomes',403),
                               ('GET','/api/v1/user?x=1',403),('GET','/api/v1/summary',403)]
    if demo: checks.extend([('POST','/api/v1/income',403),('DELETE','/api/v1/user',403)])
    for method,path,status in checks:
        c=http.client.HTTPSConnection(host,context=ctx,timeout=4)
        c.request(method,path)
        r=c.getresponse()
        assert r.status==status
        if status==200: assert r.read(8)==b'{}' and not r.getheader('Set-Cookie')
        c.close()
    trust_peer(root)
    return listener

def trust_peer(root):
    # Only the temporary profile trusts the disposable, name-constrained test CA.
    import ctypes as c
    nss=c.CDLL('libsmime3.so')
    ptr=c.c_void_p
    def fn(name,out,*args):
        f=getattr(nss,name)
        f.argtypes=args
        f.restype=out
        return f
    for file in ('cert9.db','key4.db','pkcs11.txt','cert_override.txt'):
        (root/file).unlink(missing_ok=True)
    assert fn('NSS_InitReadWrite',c.c_int,c.c_char_p)(b'sql:'+os.fsencode(root))==0
    db=fn('CERT_GetDefaultCertDB',ptr)()
    der=ssl.PEM_cert_to_DER_cert(Path('/public/ca.pem').read_text())
    cert=fn('CERT_DecodeCertFromPackage',ptr,c.c_char_p,c.c_int)(der,len(der))
    assert db and cert
    slot=fn('PK11_GetInternalKeySlot',ptr)()
    assert slot
    if fn('PK11_NeedUserInit',c.c_int,ptr)(slot):
        assert fn('PK11_InitPin',c.c_int,ptr,c.c_char_p,c.c_char_p)(slot,None,b'')==0
    assert fn('PK11_ImportCert',c.c_int,ptr,ptr,c.c_ulong,c.c_char_p,c.c_int)(slot,cert,0,b'Local form check',0)==0
    fn('CERT_DestroyCertificate',None,ptr)(cert)
    cert=fn('CERT_FindCertByNickname',ptr,ptr,c.c_char_p)(db,b'Local form check')
    assert cert
    trust=(c.c_uint*3)()
    assert fn('CERT_DecodeTrustString',c.c_int,ptr,c.c_char_p)(trust,b'C,,')==0
    assert fn('CERT_ChangeCertTrust',c.c_int,ptr,ptr,ptr)(db,cert,trust)==0
    fn('PK11_FreeSlot',None,ptr)(slot)
    fn('CERT_DestroyCertificate',None,ptr)(cert)
    assert fn('NSS_Shutdown',c.c_int)()==0
