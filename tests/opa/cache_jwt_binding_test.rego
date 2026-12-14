# A per-chute cache mount must match the chute_id of a launch token that verifies under the
# launch-token public key; cluster users' workloads need an unexpired token, and every pod's token
# must name the image its chute container is pinned to.
package kubernetes.admission

import future.keywords.if
import future.keywords.in

# Generated with a throwaway P-256 key; only its public half is kept.
jwt_public_key := `-----BEGIN PUBLIC KEY-----
MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE3hxTn0iFzKIY9Ajhxl1VvcbUU+kZ
8d/QfnhAMlJsL+fCSi4Gbf75JykL5ljvfInfX9trC1hPfbHxarC+/RNaLw==
-----END PUBLIC KEY-----
`

jwt_valid_abc := "eyJhbGciOiJFUzI1NiIsInR5cCI6IkpXVCJ9.eyJjaHV0ZV9pZCI6ImNodXRlLWFiYyIsInN1YiI6ImNmZy0xIiwiaXNzIjoiY2h1dGVzIiwiaWF0IjoxLCJleHAiOjIwMDAwMDAwMDAsImltYWdlX29jaV9kaWdlc3QiOiJzaGEyNTY6YWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYSJ9.nofen_ghoWUJ-iEvpIv1vdbT-_12eCgIrQSBScsOMDbWYfNsemYIHo9Z_M20-7zqRkIBbuVI4aTq6QqFizewzQ"

jwt_valid_other := "eyJhbGciOiJFUzI1NiIsInR5cCI6IkpXVCJ9.eyJjaHV0ZV9pZCI6ImNodXRlLW90aGVyIiwic3ViIjoiY2ZnLTEiLCJpc3MiOiJjaHV0ZXMiLCJpYXQiOjEsImV4cCI6MjAwMDAwMDAwMCwiaW1hZ2Vfb2NpX2RpZ2VzdCI6InNoYTI1NjphYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhIn0.4EgRWt8seZPQovM-lQrngN_GP2IQgXNQk0m5zP6mfPk6zH7ikrxrDkObKOecv9F-7y5xReNSmKWN9WoK4NtP0Q"

jwt_forged_abc := "eyJhbGciOiJFUzI1NiIsInR5cCI6IkpXVCJ9.eyJjaHV0ZV9pZCI6ImNodXRlLWFiYyIsInN1YiI6ImNmZy0xIiwiaXNzIjoiY2h1dGVzIiwiaWF0IjoxLCJleHAiOjIwMDAwMDAwMDAsImltYWdlX29jaV9kaWdlc3QiOiJzaGEyNTY6YWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYSJ9.CN52OE6v6_KMKbtpd0-aWMvBsmvsV6kQOyZ41vkwLJeLNWZsodddQbFnmOPAehDZL84xhFCsCPvHIGZMyeB3Mw"

jwt_expired_abc := "eyJhbGciOiJFUzI1NiIsInR5cCI6IkpXVCJ9.eyJjaHV0ZV9pZCI6ImNodXRlLWFiYyIsInN1YiI6ImNmZy0xIiwiaXNzIjoiY2h1dGVzIiwiaWF0IjoxLCJleHAiOjEwMDAsImltYWdlX29jaV9kaWdlc3QiOiJzaGEyNTY6YWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYSJ9.qiFJdaOOLvdl-ZglCwebzLshGQx_IDae0VRxJ6IYXyMPJH6UILsXyD79-i5I5Qa34c6PSwanrZk9EV5sQxDqxQ"

jwt_no_digest_abc := "eyJhbGciOiJFUzI1NiIsInR5cCI6IkpXVCJ9.eyJjaHV0ZV9pZCI6ImNodXRlLWFiYyIsInN1YiI6ImNmZy0xIiwiaXNzIjoiY2h1dGVzIiwiaWF0IjoxLCJleHAiOjIwMDAwMDAwMDB9.qayY6WVGwBGh8Q6XkGp0FAkjkIZeupZ2T7CiuOVffc5O9tt84k6I4owf4KwGPHJf-usoP9hfD6Pa0QrhSvk90w"

jwt_wrong_iss_abc := "eyJhbGciOiJFUzI1NiIsInR5cCI6IkpXVCJ9.eyJjaHV0ZV9pZCI6ImNodXRlLWFiYyIsInN1YiI6ImNmZy0xIiwiaXNzIjoic29tZW9uZS1lbHNlIiwiaWF0IjoxLCJleHAiOjIwMDAwMDAwMDAsImltYWdlX29jaV9kaWdlc3QiOiJzaGEyNTY6YWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYSJ9.wEBDuY47awQ2zNKzWw_DovmNI0wSLZIPW5R0mr5dB9EuYwxqcZIrGrH8komGNyKjkHnZaIdlfhHZKMjSK4KDIg"

jwt_hs256_abc := "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJjaHV0ZV9pZCI6ImNodXRlLWFiYyIsInN1YiI6ImNmZy0xIiwiaXNzIjoiY2h1dGVzIiwiaWF0IjoxLCJleHAiOjIwMDAwMDAwMDAsImltYWdlX29jaV9kaWdlc3QiOiJzaGEyNTY6YWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYSJ9.5oW_Fl5j7zdPHboP8Z8eK1g1FvOCkpzyUS6X87FL8Io"

jwt_now := 1700000000000000000

jwt_digest_a := concat("", ["sha256:", concat("", [x | some _ in numbers.range(1, 64); x := "a"])])

jwt_digest_b := concat("", ["sha256:", concat("", [x | some _ in numbers.range(1, 64); x := "b"])])

jwt_spec(token, cache_path, image) := {
	"securityContext": {"runAsUser": 1000},
	"containers": [{
		"name": "chute",
		"image": image,
		"command": ["chutes", "run", "x"],
		"env": [{"name": "CHUTES_LAUNCH_JWT", "value": token}],
	}],
	"volumes": [{"name": "cache", "hostPath": {"path": cache_path}}],
}

jwt_pinned := sprintf("registry.chutes.ai/org/chute@%s", [jwt_digest_a])

jwt_request(kind, object, user) := {
	"operation": "CREATE",
	"namespace": "chutes",
	"kind": {"kind": kind},
	"userInfo": {"username": user},
	"object": object,
}

jwt_pod(token, cache_path, image, user) := jwt_request(
	"Pod",
	{"metadata": {"labels": {"chutes/chute": "true", "chutes/config-id": "cfg-1", "chutes/chute-id": "chute-abc"}}, "spec": jwt_spec(token, cache_path, image)},
	user,
)

jwt_job(token, cache_path, image) := jwt_request(
	"Job",
	{"spec": {"template": {"spec": jwt_spec(token, cache_path, image)}}},
	"miner",
)

jwt_controller := "system:serviceaccount:kube-system:job-controller"

jwt_input(req) := {"request": req, "launch_token_public_key": jwt_public_key}

jwt_mismatch(path) := sprintf(
	"Chutes namespace: cache hostPath '%s' does not match the chute_id in this pod's launch token",
	[path],
)

# The binding denials; the plain-token denial has its own tests below.
jwt_denials(inp) := {m |
	some m in deny with input as inp with time.now_ns as jwt_now
	contains(m, "launch token")
	m != chutes_launch_plain_msg
}

# --- the legitimate cases -------------------------------------------------------

test_allow_a_miner_job_with_a_valid_token_and_a_tagged_image if {
	count(jwt_denials(jwt_input(jwt_job(jwt_valid_abc, "/var/snap/cache/chute-abc", "registry.chutes.ai/org/chute:1")))) == 0
}

test_allow_the_controller_pod_pinned_to_the_token_image if {
	count(jwt_denials(jwt_input(jwt_pod(jwt_valid_abc, "/var/snap/cache/chute-abc", jwt_pinned, jwt_controller)))) == 0
}

test_allow_a_miner_pod_pinned_to_the_token_image if {
	count(jwt_denials(jwt_input(jwt_pod(jwt_valid_abc, "/var/snap/cache/chute-abc", jwt_pinned, "miner")))) == 0
}

# A controller re-creating a pod from an unchanged template after the token expired.
test_allow_an_expired_token_on_a_controller_pod if {
	count(jwt_denials(jwt_input(jwt_pod(jwt_expired_abc, "/var/snap/cache/chute-abc", jwt_pinned, jwt_controller)))) == 0
}

# --- the cache path must be the token's chute -------------------------------------

test_deny_cache_path_for_a_different_chute if {
	every user in ["miner", jwt_controller] {
		jwt_mismatch("/var/snap/cache/chute-victim") in jwt_denials(jwt_input(jwt_pod(jwt_valid_abc, "/var/snap/cache/chute-victim", jwt_pinned, user)))
	}
}

test_deny_when_token_names_another_chute if {
	jwt_mismatch("/var/snap/cache/chute-abc") in jwt_denials(jwt_input(jwt_job(jwt_valid_other, "/var/snap/cache/chute-abc", "registry.chutes.ai/org/chute:1")))
}

# --- the token must verify --------------------------------------------------------

test_deny_tokens_that_do_not_verify if {
	every token in [jwt_forged_abc, jwt_wrong_iss_abc, jwt_hs256_abc, "not-a-jwt"] {
		every req in [
			jwt_job(token, "/var/snap/cache/chute-abc", "registry.chutes.ai/org/chute:1"),
			jwt_pod(token, "/var/snap/cache/chute-abc", jwt_pinned, jwt_controller),
		] {
			jwt_mismatch("/var/snap/cache/chute-abc") in jwt_denials(jwt_input(req))
		}
	}
}

# Signed by a second throwaway key (only its public half kept): tokens with no chute_id, an empty
# one and a number.
jwt_no_chute_id_public_key := `-----BEGIN PUBLIC KEY-----
MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEidJHcPXfCRvkpj117HIoN7tqcD7f
/uDvQeTnxIpolCAilbAjzoof/OZmeM1s8TvCW44mVVJ4Q5dYEePQkYlj6A==
-----END PUBLIC KEY-----
`

jwt_no_chute_id := [
	"eyJhbGciOiJFUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiJjZmctMSIsImlzcyI6ImNodXRlcyIsImlhdCI6MSwiZXhwIjoyMDAwMDAwMDAwLCJpbWFnZV9vY2lfZGlnZXN0Ijoic2hhMjU2OmFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWEifQ.cnC4Aab-bVzr4qWkjPlGMCkQsndacBl6WPPA-_m1LNPo2RpH5dHVhO7c0QbQFbuw12Pf9CRNVlOkgjY6W0YpcA",
	"eyJhbGciOiJFUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiJjZmctMSIsImlzcyI6ImNodXRlcyIsImlhdCI6MSwiZXhwIjoyMDAwMDAwMDAwLCJpbWFnZV9vY2lfZGlnZXN0Ijoic2hhMjU2OmFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWEiLCJjaHV0ZV9pZCI6IiJ9.q5rUnVKOLH3D3a6ktU9vJKnO9zx8DoMX908-amKBhkiME4zdnO06bbXUnfREVaTT8CLXA6po223mjQA6zYWFKg",
	"eyJhbGciOiJFUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiJjZmctMSIsImlzcyI6ImNodXRlcyIsImlhdCI6MSwiZXhwIjoyMDAwMDAwMDAwLCJpbWFnZV9vY2lfZGlnZXN0Ijoic2hhMjU2OmFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWEiLCJjaHV0ZV9pZCI6N30.oXBzxiNkw6T_o9o_0ZoIjLhYjouRbRSvvl3ASLSTyXCv_aQo5kXf30LjSw3SwHWujBp2j_n_3ne2H6HGHv4MBQ",
]

test_deny_a_token_without_a_chute_id if {
	every token in jwt_no_chute_id {
		req := jwt_pod(token, "/var/snap/cache/chute-abc", jwt_pinned, jwt_controller)
		inp := {"request": req, "launch_token_public_key": jwt_no_chute_id_public_key}
		jwt_mismatch("/var/snap/cache/chute-abc") in jwt_denials(inp)
	}
}

test_deny_without_the_public_key if {
	req := jwt_pod(jwt_valid_abc, "/var/snap/cache/chute-abc", jwt_pinned, jwt_controller)
	jwt_mismatch("/var/snap/cache/chute-abc") in jwt_denials({"request": req})
	jwt_mismatch("/var/snap/cache/chute-abc") in jwt_denials({"request": req, "launch_token_public_key": ""})
}

test_deny_when_no_token_is_present if {
	spec := object.union(jwt_spec("", "/var/snap/cache/chute-abc", jwt_pinned), {"containers": [{"name": "chute", "image": jwt_pinned}]})
	req := jwt_request("Pod", {"spec": spec}, jwt_controller)
	jwt_mismatch("/var/snap/cache/chute-abc") in jwt_denials(jwt_input(req))
}

# --- expiry, for cluster users ----------------------------------------------------

test_deny_an_expired_token_from_a_cluster_user if {
	every req in [
		jwt_job(jwt_expired_abc, "/var/snap/cache/chute-abc", "registry.chutes.ai/org/chute:1"),
		jwt_pod(jwt_expired_abc, "/var/snap/cache/chute-abc", jwt_pinned, "miner"),
	] {
		"Chutes namespace: the launch token has expired" in jwt_denials(jwt_input(req))
	}
}

# --- the pinned image must be the token's -----------------------------------------

jwt_image_msg := "Chutes namespace: the launch token's image_oci_digest is not the chute container's pinned image"

test_deny_a_pod_pinned_to_another_image if {
	other := sprintf("registry.chutes.ai/org/chute@%s", [jwt_digest_b])
	jwt_image_msg in jwt_denials(jwt_input(jwt_pod(jwt_valid_abc, "/var/snap/cache/chute-abc", other, jwt_controller)))
}

test_deny_a_pod_whose_image_is_not_pinned if {
	jwt_image_msg in jwt_denials(jwt_input(jwt_pod(jwt_valid_abc, "/var/snap/cache/chute-abc", "registry.chutes.ai/org/chute:1", jwt_controller)))
}

test_deny_a_token_without_an_image_digest if {
	jwt_image_msg in jwt_denials(jwt_input(jwt_pod(jwt_no_digest_abc, "/var/snap/cache/chute-abc", jwt_pinned, jwt_controller)))
}

# --- a pod without a per-chute cache mount still needs a token for its config ---

test_no_cache_mount_needs_only_a_token_for_its_config if {
	spec := {"containers": [{"name": "chute", "image": "registry.chutes.ai/org/chute:1"}]}
	pod := {"metadata": {"labels": {"chutes/config-id": "cfg-1"}}, "spec": spec}
	jwt_denials(jwt_input(jwt_request("Pod", pod, jwt_controller))) == {jwt_label_mismatch, jwt_chute_label_mismatch}
}

# A token-carrying Pod without a cache mount is bound to the token's image as well, so the token
# (and the one exchanged for it) reaches only a pod running the chute's own image.
jwt_no_cache_pod(image) := jwt_request(
	"Pod",
	{
		"metadata": {"labels": {"chutes/chute": "true", "chutes/config-id": "cfg-1", "chutes/chute-id": "chute-abc"}},
		"spec": {"containers": [{
			"name": "chute",
			"image": image,
			"command": ["chutes", "run", "x"],
			"env": [{"name": "CHUTES_LAUNCH_JWT", "value": jwt_valid_abc}],
		}]},
	},
	jwt_controller,
)

test_a_pod_without_a_cache_mount_is_bound_to_the_token_image if {
	count(jwt_denials(jwt_input(jwt_no_cache_pod(jwt_pinned)))) == 0
	jwt_image_msg in jwt_denials(jwt_input(jwt_no_cache_pod(sprintf("registry.chutes.ai/org/other@%s", [jwt_digest_b]))))
	jwt_image_msg in jwt_denials(jwt_input(jwt_no_cache_pod("registry.chutes.ai/org/chute:1")))
}

# --- a Pod whose token the mutating webhook exchanged -----------------------------

jwt_exchanged_pod(annotation, cache_path, image) := jwt_request(
	"Pod",
	{
		"metadata": {"labels": {"chutes/config-id": "cfg-1", "chutes/chute-id": "chute-abc"}, "annotations": {"chutes.ai/launch-token": annotation}},
		"spec": object.union(jwt_spec("", cache_path, image), {"containers": [{
			"name": "chute",
			"image": image,
			"command": ["chutes", "run", "x"],
			"env": [{
				"name": "CHUTES_LAUNCH_JWT",
				"valueFrom": {"secretKeyRef": {"name": "chute-launch-cfg-1", "key": "token"}},
			}],
		}]}),
	},
	jwt_controller,
)

test_allow_an_exchanged_token_checked_from_the_annotation if {
	count(jwt_denials(jwt_input(jwt_exchanged_pod(jwt_valid_abc, "/var/snap/cache/chute-abc", jwt_pinned)))) == 0
}

test_deny_an_exchanged_token_whose_annotation_does_not_match if {
	jwt_mismatch("/var/snap/cache/chute-abc") in jwt_denials(jwt_input(jwt_exchanged_pod(jwt_valid_other, "/var/snap/cache/chute-abc", jwt_pinned)))
	jwt_mismatch("/var/snap/cache/chute-abc") in jwt_denials(jwt_input(jwt_exchanged_pod(jwt_forged_abc, "/var/snap/cache/chute-abc", jwt_pinned)))
}

test_deny_an_exchanged_token_pinned_to_another_image if {
	image := sprintf("registry.chutes.ai/org/chute@%s", [jwt_digest_b])
	"Chutes namespace: the launch token's image_oci_digest is not the chute container's pinned image" in jwt_denials(jwt_input(jwt_exchanged_pod(jwt_valid_abc, "/var/snap/cache/chute-abc", image)))
}

# The annotation stands in for the token only when the env entry is a secretKeyRef.
test_the_annotation_is_ignored_for_a_plain_token if {
	pod := jwt_pod(jwt_valid_other, "/var/snap/cache/chute-abc", jwt_pinned, jwt_controller)
	annotated := object.union(pod, {"object": object.union(pod.object, {"metadata": {"annotations": {"chutes.ai/launch-token": jwt_valid_abc}}})})
	jwt_mismatch("/var/snap/cache/chute-abc") in jwt_denials(jwt_input(annotated))
}

# --- a chute Pod is created only with its token exchanged ----------------------------

test_deny_a_pod_created_with_a_plain_token if {
	every user in ["miner", jwt_controller] {
		chutes_launch_plain_msg in deny with input as jwt_input(jwt_pod(jwt_valid_abc, "/var/snap/cache/chute-abc", jwt_pinned, user)) with time.now_ns as jwt_now
	}
}

test_allow_a_pod_whose_token_was_exchanged if {
	not chutes_launch_plain_msg in deny with input as jwt_input(jwt_exchanged_pod(jwt_valid_abc, "/var/snap/cache/chute-abc", jwt_pinned)) with time.now_ns as jwt_now
}

# The Job's template carries the plain token; its Pod is exchanged when created.
test_allow_a_job_with_a_plain_token if {
	not chutes_launch_plain_msg in deny with input as jwt_input(jwt_job(jwt_valid_abc, "/var/snap/cache/chute-abc", "registry.chutes.ai/org/chute:1")) with time.now_ns as jwt_now
}

# --- the config-id label names the token's config -----------------------------------

jwt_label_mismatch := "Chutes namespace: the pod's config-id label is not the config of its launch token"

jwt_labelled_pod(token, config_id) := object.union(
	jwt_pod(token, "/var/snap/cache/chute-abc", jwt_pinned, jwt_controller),
	{"object": {"metadata": {"labels": {"chutes/chute": "true", "chutes/config-id": config_id}}}},
)

test_allow_a_pod_labelled_with_its_tokens_config if {
	not jwt_label_mismatch in jwt_denials(jwt_input(jwt_labelled_pod(jwt_valid_abc, "cfg-1")))
}

test_deny_a_pod_labelled_with_another_config if {
	jwt_label_mismatch in jwt_denials(jwt_input(jwt_labelled_pod(jwt_valid_abc, "cfg-2")))
}

test_deny_a_labelled_pod_without_a_token_that_verifies if {
	every token in [jwt_forged_abc, ""] {
		jwt_label_mismatch in jwt_denials(jwt_input(jwt_labelled_pod(token, "cfg-1")))
	}
}

test_an_exchanged_pod_is_checked_against_its_annotation if {
	not jwt_label_mismatch in jwt_denials(jwt_input(jwt_exchanged_pod(jwt_valid_abc, "/var/snap/cache/chute-abc", jwt_pinned)))
}

# --- the chute-id label names the token's chute ---------------------------------------

jwt_chute_label_mismatch := "Chutes namespace: the pod's chute-id label is not the chute of its launch token"

jwt_chute_labelled_pod(token, chute_id) := object.union(
	jwt_pod(token, "/var/snap/cache/chute-abc", jwt_pinned, jwt_controller),
	{"object": {"metadata": {"labels": {"chutes/chute": "true", "chutes/config-id": "cfg-1", "chutes/chute-id": chute_id}}}},
)

test_allow_a_pod_labelled_with_its_tokens_chute if {
	not jwt_chute_label_mismatch in jwt_denials(jwt_input(jwt_chute_labelled_pod(jwt_valid_abc, "chute-abc")))
}

test_deny_a_pod_labelled_with_another_chute if {
	jwt_chute_label_mismatch in jwt_denials(jwt_input(jwt_chute_labelled_pod(jwt_valid_abc, "chute-other")))
}

test_deny_a_pod_without_a_chute_id_label if {
	jwt_chute_label_mismatch in jwt_denials(jwt_input(jwt_chute_labelled_pod(jwt_valid_abc, "")))
}

test_deny_a_chute_labelled_pod_without_a_token_that_verifies if {
	every token in [jwt_forged_abc, ""] {
		jwt_chute_label_mismatch in jwt_denials(jwt_input(jwt_chute_labelled_pod(token, "chute-abc")))
	}
}
