"""Shared upload-classification and merger helper.

Centralises the file-sniffing rules so /api/parse, /api/optimize, and
/api/append-orders all share the same classifier and bundle-augmentation
logic — the same workbook should be classified the same way no matter
which endpoint receives it.

Supports five customer artefacts in any combination:
  * Routable Order Board (one or many — merged into one order list)
  * Restrictions & Locations reference workbook
  * Store Trailer Restrictions (per-store length caps; 2026-06-05 add-on)
  * Driver Schedule (daily driver/trailer profile + combo-eligible
    stores; 2026-06-05 add-on)
  * Store Groups (relay eligibility and overlapping DSD doubles areas)

Each one is optional. Order Board + Restrictions & Locations remain the
minimum pair needed to build a session; the optional add-ons enrich the
ConstraintBundle + Location objects when present.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .models import ConstraintBundle, Location
from .parser.store_groups_parser import StoreGroupsPolicy
from .parser import (
    is_customer_orders_workbook,
    is_customer_reference_workbook,
    is_driver_schedule_workbook,
    is_store_delivery_schedule_workbook,
    is_store_restrictions_workbook,
    is_store_groups_workbook,
    parse_driver_schedule,
    parse_store_restrictions,
    parse_store_groups,
)


@dataclass
class ClassifiedUploads:
    """Result of running every uploaded blob through the sniff classifiers."""

    customer_orders: list[bytes] = field(default_factory=list)
    customer_order_names: list[str | None] = field(default_factory=list)
    customer_reference: bytes | None = None
    store_restrictions: bytes | None = None
    driver_schedule: bytes | None = None
    # Store Delivery Days (which days each store takes each commodity).
    delivery_schedule: bytes | None = None
    delivery_schedule_name: str | None = None
    store_groups: bytes | None = None
    store_groups_policy: StoreGroupsPolicy | None = None
    legacy_blobs: list[tuple[bytes, str | None]] = field(default_factory=list)

    @property
    def has_customer_pair(self) -> bool:
        return bool(self.customer_orders) and self.customer_reference is not None

    def summary(self) -> dict[str, Any]:
        return {
            "customer_orders": len(self.customer_orders),
            "customer_reference": bool(self.customer_reference),
            "store_restrictions": bool(self.store_restrictions),
            "driver_schedule": bool(self.driver_schedule),
            "delivery_schedule": bool(self.delivery_schedule),
            "store_groups": self.store_groups is not None or self.store_groups_policy is not None,
            "legacy_blobs": len(self.legacy_blobs),
        }


def classify_uploads(uploads: list[tuple[bytes, str | None]]) -> ClassifiedUploads:
    """Walk every (blob, filename) tuple and place it in the right bucket.

    Filename hints are NOT trusted — sheet-sniffing wins so a renamed
    workbook still gets the right treatment. Store Groups headings are
    checked first, followed by:
      1. Store Trailer Restrictions (very specific column shape).
      2. Driver Schedule (multi-sheet day-of-week pattern).
      3. Store Delivery Days (commodity sheets with Sun-Sat columns).
      4. Customer reference workbook ("Locations" + at least one more
         known sheet).
      5. Customer orders workbook (any sheet with Destination + Cubes +
         Commodity columns).
      6. Otherwise treated as a legacy file and classified by filename.
    """
    out = ClassifiedUploads()
    for blob, name in uploads:
        if not blob:
            continue
        if is_store_groups_workbook(blob):
            if out.store_groups is not None:
                raise ValueError("Upload only one Store Groups workbook; snapshots cannot be merged")
            out.store_groups = blob
            continue
        # Sniff in narrowest-first order to avoid false-positive overlaps.
        # Store Trailer Restrictions has the most specific header shape.
        try:
            if is_store_restrictions_workbook(blob):
                # Only honor the first one (additional copies are ignored
                # rather than silently merged — the file is a snapshot).
                if out.store_restrictions is None:
                    out.store_restrictions = blob
                continue
        except Exception:
            pass
        try:
            if is_driver_schedule_workbook(blob):
                if out.driver_schedule is None:
                    out.driver_schedule = blob
                continue
        except Exception:
            pass
        try:
            if is_store_delivery_schedule_workbook(blob):
                if out.delivery_schedule is not None and out.delivery_schedule != blob:
                    raise ValueError("Upload only one Store Delivery Days workbook")
                out.delivery_schedule = blob
                out.delivery_schedule_name = out.delivery_schedule_name or name
                continue
        except ValueError:
            raise
        except Exception:
            pass
        try:
            if is_customer_reference_workbook(blob):
                if out.customer_reference is None:
                    out.customer_reference = blob
                continue
        except Exception:
            pass
        try:
            if is_customer_orders_workbook(blob):
                out.customer_orders.append(blob)
                out.customer_order_names.append(name)
                continue
        except Exception:
            pass
        out.legacy_blobs.append((blob, name))
    return out


def apply_addons(
    locations: list[Location],
    bundle: ConstraintBundle,
    *,
    store_restrictions_blob: bytes | None = None,
    driver_schedule_blob: bytes | None = None,
    store_groups_blob: bytes | None = None,
    store_groups_policy: StoreGroupsPolicy | None = None,
) -> dict[str, Any]:
    """Mutate `locations` and `bundle` in place with data from the
    optional add-on workbooks.

    Returns a small summary dict (counts of merged stores, days, combo
    stores) that callers can echo back to the UI.

    Specifically:
      * Store Trailer Restrictions:
        - Stored on `bundle.store_restrictions`.
        - Fleet-wide singles list / LCV combos stored on
          `bundle.available_trailer_sizes_ft` / `bundle.allowed_lcv_combos`.
        - Per-store fields propagated onto matching `Location` objects
                    (`max_single_trailer_ft`, `max_lcv_relay_ft`, `max_lcv_dsd_ft`).
                    Replacement workbooks clear the previous overlay first; the legacy
                    reference cap remains unchanged and is only a fallback for stores
                    absent from the add-on workbook.
      * Driver Schedule:
        - Stored on `bundle.daily_profiles`.
        - For every store that appears in ANY day's
          `combo_eligible_stores`, the matching Location is marked
          `combo_eligible = True`.
      * Store Groups:
        - Bounded top categories set explicit relay eligibility.
        - DSD area memberships are independent and may overlap.
        - Unlisted destinations stay Direct SLC pending confirmation.
    """
    summary: dict[str, Any] = {
        "store_restrictions_applied": 0,
        "store_restriction_misses":   [],
        "daily_profiles_added":       0,
        "combo_eligible_stores":      0,
        "available_trailer_sizes_ft": [],
        "allowed_lcv_combos":         [],
    }

    locations_by_code: dict[str, Location] = {l.location_code: l for l in locations}

    if getattr(bundle, "store_groups_source", None) is None:
        bundle.store_groups_source = "Store Groups not supplied; direct doubles unavailable"
    if store_groups_blob is not None and store_groups_policy is not None:
        raise ValueError("Choose either an uploaded Store Groups workbook or a packaged policy")
    policy = parse_store_groups(store_groups_blob) if store_groups_blob is not None else store_groups_policy
    if policy is not None:
        bundle.store_group_assignments = dict(policy.relay_assignments)
        bundle.direct_doubles_groups = dict(policy.direct_doubles_groups)
        # New lists replace the old, so no pool of areas sharing a set carries over.
        bundle.direct_doubles_policy_groups = {}
        bundle.direct_doubles_shared_areas = []
        bundle.store_groups_source = "Uploaded Store Groups workbook"
        bundle.store_groups_sha256 = policy.source_sha256
        bundle.store_groups_policy_version = policy.policy_version
        bundle.store_groups_source_date = policy.source_date
        bundle.store_groups_provisional_relay_codes = policy.provisional_relay_codes
        bundle.store_groups_relay_only_codes = policy.relay_only_codes
        unlisted: list[str] = []
        for loc in locations:
            loc.relay_lane_assignment = policy.relay_assignments.get(
                loc.location_code, "Direct SLC"
            )
            loc.direct_doubles_groups = [
                area for area, codes in policy.direct_doubles_groups.items()
                if loc.location_code in codes
            ]
            if loc.location_code not in policy.relay_assignments:
                unlisted.append(loc.location_code)
        from .solver.butte_corridors import apply_butte_corridors
        summary["butte_corridor_stores"] = apply_butte_corridors(locations, bundle)
        summary["store_groups_applied"] = len(policy.relay_assignments)
        summary["store_groups_unlisted"] = sorted(unlisted)
        summary["store_groups_source_sha256"] = policy.source_sha256
        summary["store_groups_relay_override_sources"] = dict(policy.relay_override_sources)
        summary["store_groups_provisional_relay_codes"] = policy.provisional_relay_codes
        summary["store_groups_relay_only_sources"] = dict(policy.relay_only_sources)
        summary["direct_doubles_areas"] = sorted(policy.direct_doubles_groups)

    if store_restrictions_blob is not None:
        restrictions, sizes, combos = parse_store_restrictions(store_restrictions_blob)
        # A replacement workbook is authoritative. Clear every prior add-on
        # value before applying its rows so omitted stores cannot retain stale
        # N/A/cap rules. Older sessions may have had their legacy cap tightened
        # by a previous build; restore it to the prior fleet maximum first.
        previous_fleet_max = max(bundle.available_trailer_sizes_ft, default=None)
        previous_restricted_codes = {
            restriction.store_code for restriction in bundle.store_restrictions
        }
        for loc in locations:
            had_restriction = (
                loc.has_store_trailer_restriction()
                or loc.location_code in previous_restricted_codes
            )
            if had_restriction and previous_fleet_max is not None:
                loc.max_trailer_length_ft = max(
                    loc.max_trailer_length_ft, previous_fleet_max,
                )
            loc.store_trailer_restriction_known = False
            loc.max_single_trailer_ft = None
            loc.max_lcv_relay_ft = None
            loc.max_lcv_dsd_ft = None
        bundle.store_restrictions = restrictions
        bundle.available_trailer_sizes_ft = sizes
        bundle.allowed_lcv_combos = combos
        summary["available_trailer_sizes_ft"] = list(sizes)
        summary["allowed_lcv_combos"]         = list(combos)
        misses: list[str] = []
        for r in restrictions:
            loc = locations_by_code.get(r.store_code)
            if loc is None:
                misses.append(r.store_code)
                continue
            loc.max_single_trailer_ft = r.max_single_trailer_ft
            loc.max_lcv_relay_ft      = r.max_lcv_relay_ft
            loc.max_lcv_dsd_ft        = r.max_lcv_dsd_ft
            loc.store_trailer_restriction_known = True
            summary["store_restrictions_applied"] += 1
        summary["store_restriction_misses"] = misses

    if driver_schedule_blob is not None:
        profiles = parse_driver_schedule(driver_schedule_blob)
        bundle.daily_profiles = profiles
        summary["daily_profiles_added"] = len(profiles)
        # Union of every day's combo-eligible store list. A store needs to
        # be flagged at least once in the week to qualify for combos.
        all_combo: set[str] = set()
        for prof in profiles:
            for s in prof.combo_eligible_stores:
                all_combo.add(str(s))
        for loc in locations:
            loc.combo_eligible = loc.location_code in all_combo
        summary["combo_eligible_stores"] = sum(1 for l in locations if l.combo_eligible)

    # Operating policy: the three-axle 53' is struck, a 53', 48', 45' and 40'
    # single is rated 42,000 lb, and a 40/28 set joins the equipment. This runs before the cube chart so the
    # chart reaches the set it adds.
    if policy is not None or getattr(bundle, "trailer_ratings_version", None):
        from .solver.trailer_ratings import apply_trailer_ratings
        summary["trailer_ratings"] = apply_trailer_ratings(bundle)

    # Operating policy: the new SLC cube chart replaces the
    # reference workbook's cube by stops; 2026-11-16: no stop limit besides the cube.
    if policy is not None or getattr(bundle, "cube_chart_version", None):
        from .solver.cube_chart import apply_cube_chart
        summary["cube_chart"] = apply_cube_chart(bundle)

    # Operating policy: after the store caps, fourteen Montana
    # stores take 48/28 sets only and the 2-mile rule is lifted for the rest.
    if policy is not None or getattr(bundle, "montana_sets_version", None):
        from .solver.montana_sets import apply_montana_set_policy
        summary["montana_sets"] = apply_montana_set_policy(locations, bundle)

    # Operating policy: seven of those stores take a set of 40s
    # when the pup is dropped before the restricted road.
    if policy is not None or getattr(bundle, "pup_drop_version", None):
        from .solver.pup_drop import apply_pup_drop
        summary["pup_drop"] = apply_pup_drop(locations, bundle)

    # Operating policy: the Highline stores run in three days
    # with a layover before the first delivery and one after the last.
    if policy is not None or getattr(bundle, "highline_version", None):
        from .solver.highline import apply_highline
        summary["highline"] = apply_highline(bundle)

    # Operating policy: four Boise relay
    # stores are delivered on the way, each once with both trailers.
    if policy is not None or getattr(bundle, "boise_en_route_version", None):
        from .solver.boise_en_route import apply_boise_en_route
        summary["boise_en_route_stores"] = apply_boise_en_route(bundle)

    # Operating policy: stores routed apart, and stores that
    # always ride together.
    if policy is not None or getattr(bundle, "store_pairs_version", None):
        from .solver.store_pairs import apply_store_pairs
        summary["store_pair_rules"] = apply_store_pairs(bundle)

    return summary
