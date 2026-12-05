VALIDATOR_HEADER = "X-Chutes-Validator"
HOTKEY_HEADER = "X-Chutes-Hotkey"
MINER_HEADER = "X-Chutes-Miner"
NONCE_HEADER = "X-Chutes-Nonce"
SIGNATURE_HEADER = "X-Chutes-Signature"
NONCE_MAX_AGE_SECONDS = 30

# The address of the chute pod a request came from. Set by the attestation proxy's internal
# port, which chute pods call, to the address the request arrived from; removed from every
# request the proxy forwards from anywhere else. The attestation service issues a request
# that carries it a quote for that chute pod, or none.
CHUTE_POD_IP_HEADER = "X-Chute-Pod-IP"

# The VM's single mTLS client identity, minted at boot by the vm-tls role. It is presented for
# ALL mTLS between the VM and Chutes (registry.chutes.ai pulls, cvm.chutes.ai log/API egress, every
# CVM->API call); the API validates it against the per-VM CA registered at /provision. One source of
# truth for the path so a role change touches one place, not each consumer. (The on-disk dir is named
# registry-tls/ for legacy reasons — the identity is not registry-specific.)
MTLS_CLIENT_CERT = "/run/chutes/registry-tls/client.crt"
MTLS_CLIENT_KEY = "/run/chutes/registry-tls/client.key"

# The root certificates Chutes hosts (cvm.chutes.ai, registry.chutes.ai, api.chutes.ai) chain
# to, installed by the chutes-tls-roots role. Connections to those hosts use this file as their
# trust store; its directory holds nothing else.
CHUTES_TLS_ROOTS = "/etc/chutes/tls/chutes-roots.crt"
