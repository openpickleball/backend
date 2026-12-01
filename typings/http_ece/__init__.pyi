# Local type stubs for the parts of http-ece that OPEN uses (web push
# encryption, ADR 0075). The package ships none.
from cryptography.hazmat.primitives.asymmetric import ec

class ECEException(Exception): ...

def encrypt(
    content: bytes,
    salt: bytes | None = ...,
    key: bytes | None = ...,
    private_key: ec.EllipticCurvePrivateKey | None = ...,
    dh: bytes | ec.EllipticCurvePublicKey | None = ...,
    auth_secret: bytes | None = ...,
    keyid: bytes | None = ...,
    keylabel: str = ...,
    rs: int = ...,
    version: str = ...,
) -> bytes: ...
def decrypt(
    content: bytes,
    salt: bytes | None = ...,
    key: bytes | None = ...,
    private_key: ec.EllipticCurvePrivateKey | None = ...,
    dh: bytes | ec.EllipticCurvePublicKey | None = ...,
    auth_secret: bytes | None = ...,
    keyid: bytes | None = ...,
    keylabel: str = ...,
    rs: int = ...,
    version: str = ...,
) -> bytes: ...
