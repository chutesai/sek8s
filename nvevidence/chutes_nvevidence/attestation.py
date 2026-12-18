from nv_attestation_sdk import attestation


class NvClient:
    def gather_gpu_evidence(self, name: str, nonce: str):
        return self._gather(name, nonce, attestation.Devices.GPU)

    def gather_switch_evidence(self, name: str, nonce: str):
        """Evidence for every NVSwitch the guest has; empty on a host without any."""
        return self._gather(name, nonce, attestation.Devices.SWITCH)

    def _gather(self, name: str, nonce: str, device: attestation.Devices):
        client = attestation.Attestation()
        client.set_name(name)
        client.set_nonce(nonce)
        client.set_claims_version("3.0")

        client.add_verifier(device, attestation.Environment.REMOTE, "", "")

        evidence = client.get_evidence(options={"ppcie_mode": False})

        return evidence
