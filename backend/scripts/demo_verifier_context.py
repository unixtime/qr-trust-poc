"""Create the local synthetic trust records shared by the verifier demos."""

from datetime import datetime, timedelta

from backend.app.services.narrowed_verifier_poc import TrustContext
from backend.app.services.scanner_trust_store import IssuerRecord, KeyEntry
from backend.app.services.signed_schema_poc import CertificateAuthorityRecord


def build_demo_trust(certificate: CertificateAuthorityRecord, now: datetime) -> TrustContext:
    issuer_id = "acme-demo"
    not_before = now - timedelta(days=1)
    not_after = now + timedelta(days=1)
    return TrustContext(
        issuer=IssuerRecord(
            issuer_id=issuer_id,
            issuer_name=certificate.issuer_name,
            root_id="root:qrtrust-demo",
            status="active",
            issued_at=not_before,
            expires_at=not_after,
            verified_domains={"acme.example": None},
            allow_subdomains=False,
        ),
        key=KeyEntry(
            key_ref=certificate.certificate_ref,
            issuer_id=issuer_id,
            algorithm_id=certificate.algorithm_id,
            public_key_pem=certificate.public_key_pem,
            state="active",
            not_before=not_before,
            not_after=not_after,
        ),
        skew_seconds=0,
    )
