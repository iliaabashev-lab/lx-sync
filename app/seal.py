import hashlib
import json
import os
import sys
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
MAGIC = b'\x00lx1'

def _key() -> bytes:
    k = os.getenv('FARM_KEY')
    if not k:
        raise RuntimeError('не задан FARM_KEY')
    return hashlib.sha256(('lx:' + k).encode()).digest()

def seal(data: bytes) -> bytes:
    nonce = os.urandom(12)
    return MAGIC + nonce + AESGCM(_key()).encrypt(nonce, data, None)

def unseal(blob: bytes) -> bytes:
    if not blob.startswith(MAGIC):
        raise ValueError('файл не зашифрован ключом фермы')
    return AESGCM(_key()).decrypt(blob[4:16], blob[16:], None)

def seal_json(obj) -> bytes:
    return seal(json.dumps(obj, ensure_ascii=False).encode('utf-8'))

def unseal_json(blob: bytes):
    return json.loads(unseal(blob).decode('utf-8'))
if __name__ == '__main__':
    mode, src, dst = sys.argv[1:4]
    data = open(src, 'rb').read()
    open(dst, 'wb').write(seal(data) if mode == 'enc' else unseal(data))
