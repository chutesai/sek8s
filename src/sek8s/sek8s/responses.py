from typing import Optional

from pydantic import BaseModel, Field


class Workload(BaseModel):
    """What a quote says about the pod it was issued to."""

    image_digest: str = Field(
        ..., description="The sha256 image digest the pod's chute container ran."
    )


class AttestationResponse(BaseModel):
    """Attestation evidence from the guest.

    ``quote`` carries the evidence on every platform: an Intel TDX quote or the raw AMD SEV-SNP
    attestation report, base64. The API identifies which from the bytes themselves, so there is
    no discriminator to keep in step with the blob.
    """

    quote: str = Field(
        ..., description="Base64-encoded TDX quote or SEV-SNP attestation report."
    )

    nvtrust_evidence: str = Field(..., description="")

    workload: Optional[Workload] = Field(
        None,
        description=(
            "Present when the quote was issued to a pod. The first 32 bytes of the "
            "quote's report data are then sha256(nonce ‖ image digest) over raw bytes."
        ),
    )
