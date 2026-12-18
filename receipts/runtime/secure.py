"""Private, temporary Firefox profile. No browser APIs, bot or fiscal client."""
import io, os, sys, tarfile, subprocess, time, signal, stat
from pathlib import Path
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

root = Path('/profile')
vault = Path('/vault/profile.enc')
magic = b'MacNPD2'
limit = 220 * 1024**2

def unlock(password):
    if not os.path.ismount(root) or not any(
        line.split()[1:3] == ['/profile','tmpfs'] for line in open('/proc/mounts')
    ):
        raise RuntimeError
    existing = vault.exists()
    if vault.is_symlink() or existing and vault.stat().st_size > limit + 128:
        raise ValueError
    data = vault.read_bytes() if existing else b''
    if existing and (not data.startswith(magic) or len(data)<51):
        raise ValueError
    header = data[:23] if existing else magic + os.urandom(16)
    aes = AESGCM(Scrypt(salt=header[7:],length=32,n=2**16,r=8,p=1).derive(password))
    if existing:
        raw = aes.decrypt(data[23:35],data[35:],header)
        with tarfile.open(fileobj=io.BytesIO(raw),mode='r:') as archive:
            for ent in archive:
                if not (ent.isfile() or ent.isdir()) or ent.name.startswith('/') or '..' in Path(ent.name).parts:
                    raise ValueError
                archive.extract(ent,root,set_attrs=False)
    return aes,header

def save(aes,header):
    # Skip transient locks, special files, and links.
    def select(ent):
        if (ent.isfile() or ent.isdir()) and ent.name not in ('.parentlock','lock','parent.lock'):
            return ent
    buf = io.BytesIO()
    with tarfile.open(mode='w',fileobj=buf) as tar:
        for path in root.iterdir():
            tar.add(path,arcname=path.name,filter=select)
            if buf.tell()>limit:
                raise ValueError
    nonce=os.urandom(12)
    tmp=vault.with_suffix('.next')
    with tmp.open('wb') as f:
        f.write(header+nonce+aes.encrypt(nonce,buf.getvalue(),header))
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp,vault)
