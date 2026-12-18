import os
from pathlib import Path
from datetime import datetime,timedelta
from cryptography import x509
from cryptography.hazmat.primitives import hashes,serialization
from cryptography.hazmat.primitives.asymmetric import ec

os.umask(0o077)
for name in ("mnt","guard","driver","jobs","public","private"):
    os.chmod("/"+name,0o700)
    os.chown("/"+name,10001,10001)
if os.environ.get("REHEARSAL")=="yes":
    os.chown("/vault",10001,10001)
    os.chmod("/vault",0o700)
os.setgid(10001)
os.setuid(10001)
host="lknpd.nalog.ru"
def cert(name,key):
    return (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME,name)]))
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(datetime.utcnow()-timedelta(minutes=1))
            .not_valid_after(datetime.utcnow()+timedelta(days=90)))
ca_key=ec.generate_private_key(ec.SECP256R1())
ca=(cert("Isolated browser",ca_key).issuer_name(x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME,"Isolated browser")]))
    .add_extension(x509.BasicConstraints(ca=True,path_length=0),True)
    .add_extension(x509.NameConstraints([x509.DNSName(host)],None),True).sign(ca_key,hashes.SHA256()))
key=ec.generate_private_key(ec.SECP256R1())
leaf=(cert(host,key).issuer_name(ca.subject).add_extension(x509.BasicConstraints(ca=False,path_length=None),True)
      .add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]),False).sign(ca_key,hashes.SHA256()))
pem=serialization.Encoding.PEM
Path("/public/ca.pem").write_bytes(ca.public_bytes(pem))
Path("/private/leaf.pem").write_bytes(leaf.public_bytes(pem))
Path("/private/key.pem").write_bytes(key.private_bytes(pem,serialization.PrivateFormat.PKCS8,serialization.NoEncryption()))
