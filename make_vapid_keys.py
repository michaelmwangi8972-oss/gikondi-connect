"""Makes the keys for phone notifications. Run once:  py make_vapid_keys.py"""
import base64

from cryptography.hazmat.primitives import serialization
from py_vapid import Vapid


def b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def public_bytes(key):
    return key.public_key.public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint)


vapid = Vapid()
vapid.generate_keys()
private_raw = vapid.private_key.private_numbers().private_value.to_bytes(32, "big")
public_raw = public_bytes(vapid)

# Self-check: the private key text must load again and match the public key.
assert public_bytes(Vapid.from_string(b64(private_raw))) == public_raw, "Key check failed"

print("Add these 3 lines to your .env file. Keep the private one secret.")
print()
print("VAPID_PUBLIC_KEY=" + b64(public_raw))
print("VAPID_PRIVATE_KEY=" + b64(private_raw))
print("VAPID_SUBJECT=mailto:YOUR-EMAIL@gmail.com")