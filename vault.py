"""AES-256-GCM envelope encryption; files never expose public storage URLs."""
import os, base64, json
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import HTTPException

def key():
    value=os.getenv('VAULT_MASTER_KEY','')
    try:
        raw=base64.urlsafe_b64decode(value)
        if len(raw)!=32: raise ValueError()
        return raw
    except Exception:
        raise HTTPException(503,'Private document storage is not configured. Set VAULT_MASTER_KEY to a base64 encoded 32-byte key.')
def encrypt(data: bytes, context: str):
    nonce=os.urandom(12)
    return base64.b64encode(nonce+AESGCM(key()).encrypt(nonce,data,context.encode())).decode()
def decrypt(value: str, context: str):
    raw=base64.b64decode(value)
    return AESGCM(key()).decrypt(raw[:12],raw[12:],context.encode())
def seal_json(value, context): return encrypt(json.dumps(value).encode(),context)
def open_json(value, context): return json.loads(decrypt(value,context))
