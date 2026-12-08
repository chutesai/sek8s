import asyncio
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Awaitable, Callable, Dict, List, Optional, Set

from sek8s.clients.cosign import (
    CosignClient,
    CosignRateLimitError,
    CosignVerificationUnavailableError,
)
from sek8s.config import AdmissionConfig, CosignConfig, CosignVerificationConfig
from sek8s.image_utils import (
    extract_registry,
    is_digest_pinned_reference,
    is_registry_allowed,
    parse_image_reference,
    pin_to_digest,
    strip_tag,
)
from sek8s.validators.base import ValidationResult, ValidatorBase

logger = logging.getLogger(__name__)

# Re-export for backward compatibility
RateLimitError = CosignRateLimitError

# When upstream registry returns 429, pause all cosign calls for this long.
_RATE_LIMIT_BACKOFF_SECONDS = 300

# Transient errors (DNS, connection refused) are cached for a short window so we
# don't spam a broken endpoint, but retry quickly once it recovers.
_TRANSIENT_CACHE_SECONDS = 30

# How long the reason an image was not pinned is kept for the validating pass.
_PIN_FAILURE_SECONDS = 60

# Hard cap on verify cache entries to bound memory.
_CACHE_MAX_SIZE = 2048


@dataclass
class _CacheEntry:
    """Cached cosign outcome: digest success/failure, tag failure only, or transient error."""

    valid: Optional[bool]
    error: Optional[str]
    expires_at: float

    @property
    def expired(self) -> bool:
        return time.monotonic() >= self.expires_at


@dataclass
class _TagVerification:
    """Cached tag -> digest mapping from a successful cosign verification.

    The mutating webhook pins pod images to this digest.
    """

    digest: str
    verified_at: float
    ttl: float

    @property
    def expired(self) -> bool:
        return time.monotonic() >= (self.verified_at + self.ttl)


@dataclass
class ValidationContext:
    """Context passed to validation rules: config, request, and pre-extracted data.

    image_keys (the cosign keys each image may be verified under) is populated in
    _get_rules_for_context. Rules are generic and only read context; they are not aware
    of namespace or rule-set identity.
    """

    config: AdmissionConfig
    request: dict
    namespace: str
    images: List[str]
    cosign_config: CosignConfig
    validator: "CosignValidator"
    image_keys: Dict[str, Set[Path]] = field(default_factory=dict)


# Rule type: async bound method (ctx) -> list of violation strings (empty if none)
Rule = Callable[[ValidationContext], Awaitable[List[str]]]


def _container_images(obj: Dict, field: str) -> Set[str]:
    """Images in `field` (containers, initContainers, ...) of a Pod, a workload's template, or a
    CronJob's job template."""
    spec = obj.get("spec", {}) or {}
    template = (spec.get("template") or {}).get("spec") or {}
    job_template = ((spec.get("jobTemplate") or {}).get("spec") or {}).get(
        "template"
    ) or {}
    images: Set[str] = set()
    for pod_spec in (spec, template, job_template.get("spec") or {}):
        images.update(
            c.get("image", "") for c in pod_spec.get(field) or [] if c.get("image")
        )
    return images


class CosignValidator(ValidatorBase):
    """Validator that verifies container image signatures using cosign.

    Caching (key = full image string):

    - **Digest-pinned** — cache success and failure with configured TTLs.
    - **Tag-only** — never cache success (tag can move). Cache **invalid** signature
      results for ``tag_failure_cache_ttl_seconds`` so kube retries do not hammer
      the registry. Set TTL to ``0`` to disable.
    - **Tag -> digest** — after a successful verify of a tag, store the verified
      digest in ``_tag_cache`` for the image's pin TTL.  The mutating webhook pins
      pod images to that digest (``resolve_pinned_digest``), and the subsequent
      validating pass hits the digest-pinned cache without a registry call.
    - **Transient** errors (any ref) — short TTL to avoid spamming a broken upstream.

    Upstream HTTP 429 from cosign/registry triggers a global cooldown (reactive only;
    there is no proactive admission-side RPM throttle).
    """

    def __init__(self, config: AdmissionConfig):
        super().__init__(config)
        self.cosign_config = CosignConfig()
        self._cosign_client = CosignClient()
        self._cache: Dict[str, _CacheEntry] = {}
        self._tag_cache: Dict[str, _TagVerification] = {}
        self._pin_tasks: Dict[str, "asyncio.Task[Optional[str]]"] = {}
        self._pin_failures: Dict[str, tuple[str, float]] = {}
        self._rate_limited_until = 0.0

    # ------------------------------------------------------------------
    # Rule sets
    # ------------------------------------------------------------------

    @property
    def _chutes_rules(self) -> List[Rule]:
        """Rule set for chutes namespace: require config, key, and verify."""
        return [
            self._require_cosign_config,
            self._reject_disabled,
            self._require_key_verification,
            self._require_ctx_key,
            self._verify_cosign_config,
        ]

    @property
    def _default_rules(self) -> List[Rule]:
        """Rule set for every namespace: the image's key is one it may use, and it verifies."""
        return [self._require_ctx_key, self._verify_cosign_config]

    def _get_rules_for_context(self, ctx: ValidationContext) -> List[Rule]:
        """Return the rule set to run for the given validation context.

        Builds the union of rule sets for the context and deduplicates so rule sets
        can overlap without running the same rule twice. Order of rules does not
        affect the outcome (allow/deny or which violations are found), only the
        order of messages in the denial string.
        """
        ctx.image_keys = self._image_keys(ctx)
        rules: set = set()
        if ctx.namespace == "chutes":
            rules.update(self._chutes_rules)

        rules.update(self._default_rules)

        return list(rules)

    def _image_keys(self, ctx: ValidationContext) -> Dict[str, Set[Path]]:
        """The keys each image may be verified under.

        In the chutes namespace the `containers` list runs the chute (chutes key); everything
        else, init and ephemeral containers included, runs system images (system key). Every
        other namespace runs system images only, so the chutes key is accepted nowhere else. An
        image used both in `containers` and elsewhere in the pod may use neither key.
        """
        system = {self.config.system_public_key_path}
        if ctx.namespace != "chutes":
            return {image: system for image in ctx.images}
        chutes = {self.config.chutes_public_key_path}
        obj = ctx.request.get("object", {})
        main = _container_images(obj, "containers")
        others = _container_images(obj, "initContainers") | _container_images(
            obj, "ephemeralContainers"
        )
        keys: Dict[str, Set[Path]] = {}
        for image in ctx.images:
            if image in main and image in others:
                keys[image] = set()
            else:
                keys[image] = chutes if image in main else system
        return keys

    # ------------------------------------------------------------------
    # Validate entry point
    # ------------------------------------------------------------------

    async def validate(self, admission_review: Dict) -> ValidationResult:
        """Validate admission request: for pod-like resources with images,
        require valid cosign signatures; allow otherwise."""
        request = admission_review.get("request", {})

        kind = request.get("kind", {}).get("kind", "")
        if kind not in [
            "Pod",
            "Deployment",
            "StatefulSet",
            "DaemonSet",
            "Job",
            "CronJob",
            "ReplicaSet",
        ]:
            return ValidationResult.allow()

        if request.get("operation") == "DELETE":
            return ValidationResult.allow()

        obj = request.get("object", {})
        images = self.extract_images(obj)
        namespace = request.get("namespace", "default")

        pod_name = obj.get("metadata", {}).get("name", "Unknown")
        logger.debug(f"Found {len(images)} images for pod {pod_name}")

        if not images:
            return ValidationResult.allow()

        ctx = ValidationContext(
            config=self.config,
            request=request,
            namespace=namespace,
            images=images,
            cosign_config=self.cosign_config,
            validator=self,
        )
        rules = self._get_rules_for_context(ctx)

        violations: List[str] = []
        for rule in rules:
            try:
                violations.extend(await rule(ctx))
            except CosignVerificationUnavailableError as e:
                logger.warning(f"Cosign verification unavailable (network/infra): {e}")
                return ValidationResult.deny(
                    f"Cosign verification unavailable (network/infra): {e}"
                )
            except RateLimitError as e:
                logger.warning(f"Rate limited: {e}")
                violations.append(str(e))
                break
            except Exception as e:
                logger.exception(f"Rule {getattr(rule, '__name__', rule)} failed")
                violations.append(f"Verification failed: {str(e)}")

        if violations:
            return ValidationResult.deny("; ".join(violations))
        return ValidationResult.allow()

    # ------------------------------------------------------------------
    # Generic rules
    # ------------------------------------------------------------------

    async def _require_cosign_config(self, ctx: ValidationContext) -> List[str]:
        """Report any image that has no cosign configuration (used in rule sets that require config for all images)."""
        violations: List[str] = []
        seen: set = set()
        for image in ctx.images:
            if image in seen:
                continue
            seen.add(image)
            registry, org, repo, _ = parse_image_reference(image)
            vc = ctx.cosign_config.get_verification_config(registry, org, repo)
            if not vc:
                violations.append(f"Image {image} has no cosign configuration")
        return violations

    async def _reject_disabled(self, ctx: ValidationContext) -> List[str]:
        """Report any image that has verification disabled (used in rule sets that require verification)."""
        violations: List[str] = []
        seen: set = set()
        for image in ctx.images:
            if image in seen:
                continue
            seen.add(image)
            registry, org, repo, _ = parse_image_reference(image)
            vc = ctx.cosign_config.get_verification_config(registry, org, repo)
            if vc and (
                vc.verification_method == "disabled" or not vc.require_signature
            ):
                violations.append(f"Image {image} has verification disabled")
        return violations

    async def _require_key_verification(self, ctx: ValidationContext) -> List[str]:
        """Report any image not using key-based verification (used in rule sets that require a key)."""
        violations: List[str] = []
        seen: set = set()
        for image in ctx.images:
            if image in seen:
                continue
            seen.add(image)
            registry, org, repo, _ = parse_image_reference(image)
            vc = ctx.cosign_config.get_verification_config(registry, org, repo)
            if vc and (vc.verification_method != "key" or vc.public_key is None):
                violations.append(f"Image {image} must use key-based verification")
        return violations

    async def _require_ctx_key(self, ctx: ValidationContext) -> List[str]:
        """Report any image whose configured cosign key is not one of ctx.image_keys[image]."""
        violations: List[str] = []
        seen: set = set()
        for image in ctx.images:
            if image in seen:
                continue
            seen.add(image)
            registry, org, repo, _ = parse_image_reference(image)
            vc = ctx.cosign_config.get_verification_config(registry, org, repo)
            if (
                vc
                and vc.public_key is not None
                and vc.public_key not in ctx.image_keys.get(image, set())
            ):
                violations.append(
                    f"Image {image} uses a cosign key not accepted for it in {ctx.namespace}"
                )
        return violations

    async def _verify_cosign_config(self, ctx: ValidationContext) -> List[str]:
        """Verify signatures for images that have verification config enabled;
        refuse images no rule covers; skip those whose rule disables verification."""
        violations: List[str] = []
        seen: set = set()
        obj_meta = ctx.request.get("object", {}).get("metadata", {})
        resource_kind = ctx.request.get("kind", {}).get("kind", "Unknown")
        resource_name = obj_meta.get("name") or obj_meta.get("generateName", "unknown")
        # Images an UPDATE leaves as they were are not held to the digest rule.
        unchanged = set(self.extract_images(ctx.request.get("oldObject") or {}))

        for image in ctx.images:
            if image in seen:
                continue
            seen.add(image)
            registry, org, repo, _ = parse_image_reference(image)
            logger.debug(
                f"Parsed image {image} -> registry={registry}, org={org}, repo={repo}"
            )
            vc = ctx.cosign_config.get_verification_config(registry, org, repo)
            if not vc:
                violations.append(
                    f"Image {image}: no signature rule covers {registry}/{org}/{repo}"
                )
                continue
            if vc.verification_method == "disabled" or not vc.require_signature:
                logger.debug(
                    f"Signature verification disabled for {registry}/{org}/{repo}"
                )
                continue
            if (
                resource_kind == "Pod"
                and image not in unchanged
                and not is_digest_pinned_reference(image)
            ):
                violations.append(
                    f"Image {image} must be referenced by digest in a Pod: "
                    + self._unpinned_reason(image, ctx.request.get("operation", ""))
                )
                continue
            try:
                is_valid = await ctx.validator._verify_image_signature(
                    image,
                    vc,
                    resource_kind=resource_kind,
                    resource_name=resource_name,
                    namespace=ctx.namespace,
                )
                if not is_valid:
                    violations.append(
                        f"Image {image} has invalid or missing signature (registry: {registry}, org: {org})"
                    )
            except CosignVerificationUnavailableError:
                raise
            except RateLimitError:
                raise
            except Exception as e:
                logger.error(f"Error verifying image {image}: {e}")
                violations.append(f"Verification failed for {image}: {str(e)}")
        return violations

    # ------------------------------------------------------------------
    # Core verify + cache
    # ------------------------------------------------------------------

    def _read_cache(self, image: str, digest_pinned: bool) -> Optional[bool]:
        """Return cached bool result, or None if miss. Raises on cached transient error."""
        entry = self._cache.get(image)
        if not entry or entry.expired:
            return None
        if entry.valid is None:
            raise CosignVerificationUnavailableError(entry.error or "")
        if entry.valid is False:
            logger.info(f"Cosign cache hit for {image} (cached invalid signature)")
            return False
        if digest_pinned:
            logger.info(f"Cosign cache hit for {image} (valid=True)")
            return True
        return None

    async def _verify_image_signature(
        self,
        image: str,
        verification_config: CosignVerificationConfig,
        resource_kind: str = "Unknown",
        resource_name: str = "unknown",
        namespace: str = "default",
    ) -> bool:
        """Verify image signature with registry-friendly caching (see class docstring)."""
        digest_pinned = is_digest_pinned_reference(image)

        cached = self._read_cache(image, digest_pinned)
        if cached is not None:
            return cached
        # A tag verified within its pin TTL needs no second run; pods are pinned
        # to that same digest.
        if not digest_pinned and self.get_pinned_digest(image):
            return True

        if self._rate_limited_until and time.monotonic() < self._rate_limited_until:
            raise RateLimitError(
                "Cosign verification paused due to upstream rate limiting"
            )

        try:
            valid, verified_digest = await self._cosign_client.verify(
                image,
                verification_config,
                timeout=self.cosign_config.verify_timeout_seconds,
            )
        except CosignVerificationUnavailableError as e:
            self._put(image, None, str(e), _TRANSIENT_CACHE_SECONDS)
            raise
        except CosignRateLimitError:
            self._rate_limited_until = time.monotonic() + _RATE_LIMIT_BACKOFF_SECONDS
            raise
        except Exception as e:
            logger.error(f"cosign verify exception for {image}: {e}")
            valid = False
            verified_digest = None

        if digest_pinned:
            ttl = (
                self.cosign_config.success_cache_ttl_seconds
                if valid
                else self.cosign_config.failure_cache_ttl_seconds
            )
            self._put(image, valid, None, float(ttl))
        elif not valid:
            ttl = self.cosign_config.tag_failure_cache_ttl_seconds
            if ttl > 0:
                self._put(image, False, None, float(ttl))
        elif valid and verified_digest:
            pin_ttl = self.cosign_config.get_pin_ttl(strip_tag(image))
            self._put_tag(image, verified_digest, float(pin_ttl))
            # The pinned reference is what the validating pass sees next.
            self._put(
                pin_to_digest(image, verified_digest),
                True,
                None,
                float(self.cosign_config.success_cache_ttl_seconds),
            )
            logger.info(
                "Cached tag pin: %s -> %s (TTL %ds)", image, verified_digest, pin_ttl
            )

        return valid

    def get_pinned_digest(self, image: str) -> Optional[str]:
        """Return the verified digest cached for a tag-only image, if within TTL."""
        entry = self._tag_cache.get(image)
        if entry and not entry.expired:
            return entry.digest
        return None

    async def resolve_pinned_digest(self, image: str) -> Optional[str]:
        """Return the digest to pin tag-only *image* to: the one cosign verified.

        ``None`` when the image's registry does not require a signature or the
        image does not verify; the validating webhook then decides on the
        unpinned reference. Concurrent callers for one image share one cosign run.
        """
        registry, org, repo, _ = parse_image_reference(image)
        vc = self.cosign_config.get_verification_config(registry, org, repo)
        if not vc or vc.verification_method == "disabled" or not vc.require_signature:
            return None

        cached = self.get_pinned_digest(image)
        if cached:
            return cached

        task = self._pin_tasks.get(image)
        if task is None:
            task = asyncio.ensure_future(self._verify_for_pin(image, vc))
            self._pin_tasks[image] = task
            task.add_done_callback(lambda _: self._pin_tasks.pop(image, None))
        # Shielded: one caller going away must not cancel the run for the others.
        return await asyncio.shield(task)

    async def _verify_for_pin(
        self, image: str, verification_config: CosignVerificationConfig
    ) -> Optional[str]:
        reason: Optional[str] = None
        digest: Optional[str] = None
        try:
            valid = await self._verify_image_signature(image, verification_config)
        except CosignVerificationUnavailableError as e:
            reason = f"registry unreachable: {str(e).strip()[:300]}"
        except RateLimitError as e:
            reason = str(e)
        else:
            if not valid:
                detail = self._cosign_client.failure_detail(image)
                reason = f"signature did not verify ({detail or 'no detail'})"
            else:
                digest = self.get_pinned_digest(image)
                if digest is None:
                    reason = "cosign verified the image but reported no digest"

        if reason is None:
            self._pin_failures.pop(image, None)
        else:
            logger.warning("Not pinning %s: %s", image, reason)
            if len(self._pin_failures) >= _CACHE_MAX_SIZE:
                self._pin_failures.clear()
            self._pin_failures[image] = (
                reason,
                time.monotonic() + _PIN_FAILURE_SECONDS,
            )
        return digest

    def _unpinned_reason(self, image: str, operation: str) -> str:
        """Explain, for a rejection message, why a Pod image is still a tag."""
        if operation != "CREATE":
            return "images are pinned only at pod creation"
        if not is_registry_allowed(
            extract_registry(image), self.config.allowed_registries
        ):
            return "its registry is not on the allow list, so it was not pinned"
        if image in self._pin_tasks:
            return (
                "cosign is still verifying it (the mutating webhook timed out "
                "first); a retry is admitted once that run finishes"
            )
        failure = self._pin_failures.get(image)
        if failure and time.monotonic() < failure[1]:
            return f"it was not pinned at pod creation, {failure[0]}"
        return (
            "the mutating webhook did not pin it (no attempt recorded; it may have "
            "timed out or been skipped, see the admission-controller log)"
        )

    def get_stats(self) -> dict:
        """Return cache and tag-pin stats."""
        active_pins = {
            img: {
                "digest": tv.digest,
                "remaining_s": round(tv.ttl - (time.monotonic() - tv.verified_at), 1),
            }
            for img, tv in self._tag_cache.items()
            if not tv.expired
        }
        return {
            "cache_size": len(self._cache),
            "tag_pin_cache_size": len(active_pins),
            "active_tag_pins": active_pins,
            "rate_limited_until": (
                self._rate_limited_until - time.monotonic()
                if self._rate_limited_until
                and time.monotonic() < self._rate_limited_until
                else 0
            ),
        }

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _put_tag(self, image: str, digest: str, ttl: float) -> None:
        if len(self._tag_cache) >= _CACHE_MAX_SIZE:
            self._tag_cache = {
                k: v for k, v in self._tag_cache.items() if not v.expired
            }
        self._tag_cache[image] = _TagVerification(
            digest=digest, verified_at=time.monotonic(), ttl=ttl
        )

    def _put(
        self,
        key: str,
        valid: Optional[bool],
        error: Optional[str],
        ttl: float,
    ) -> None:
        if len(self._cache) >= _CACHE_MAX_SIZE:
            now = time.monotonic()
            self._cache = {k: v for k, v in self._cache.items() if v.expires_at > now}
        self._cache[key] = _CacheEntry(
            valid=valid, error=error, expires_at=time.monotonic() + ttl
        )
