from typing import Optional

from pydantic import BaseModel, Field


class Workload(BaseModel):
    """What a quote says about the pod it was issued to."""

    image_digest: str = Field(
        ..., description="The sha256 image digest the pod's chute container ran."
    )
    chute_id: str = Field(
        ...,
        description="The chute of the pod's launch token (its chutes/chute-id label).",
    )
    config_id: str = Field(
        ...,
        description="The launch config of the pod's launch token (its chutes/config-id label).",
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

    gpu_evidence: str = Field(
        ..., description="GPU evidence (JSON). For a chute pod, its own GPUs only."
    )

    nvswitch_evidence: str = Field(
        ..., description="NVSwitch evidence (JSON); [] on a host without NVSwitches."
    )

    workload: Optional[Workload] = Field(
        None,
        description=(
            "Present when the quote was issued to a pod. The first 32 bytes of every quote's "
            "report data are sha256(nonce ‖ [image digest ‖] sha256(gpu_evidence) ‖ "
            "sha256(nvswitch_evidence)) over raw bytes, the digest only for a pod."
        ),
    )
