"""POST /api/move-stops/{session_id}

Deterministic manual route editing without re-solving the VRP:
  * Move a single store stop between routes or reorder on the same route.
  * Coalesce pieces of a split store onto one truck cleanly (no duplicate stops).
  * Move a portion of a stop (selected ``order_ids`` or a ``split_cube`` /
    ``split_weight_lbs`` / ``split_fraction`` slice) onto another route.
  * Move multiple stops (``stop_location_codes``) or an entire route
    (``move_all_stops: true``) onto another route.
  * Spin off a stop or partial slice onto a new route (``to_route_id: "__new__"``,
    optional ``new_trailer_config``).
  *Optionally record an inline warehouse over-cube approval reason
    (``acknowledge_over_cube_reason``) in the same edit.
  * Shortcut support for ``undo``, ``reset_to_engine_solve``, and
    ``set_trailer_config`` so Copilot's ``move_stops`` tool handles every
    manual adjustment deterministically.
"""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Body, HTTPException

from .. import plan_events
from ..solver.relay_solver import clear_relay_artifacts
from ..state import store
from .plan_editor import (
    AVG_TRUCK_SPEED_MPH,
    ENGINE_MILES_NOTE_PREFIX,
    ENGINE_VARIANCE_TARGET_PCT,
    NEW_ROUTE_SENTINEL,
    ROAD_FACTOR,
    LegLookup as _LegLookup,
    change_route_trailer,
    coalesce_stop_into_route,
    leg_miles_minutes as _leg_miles_minutes,
    make_new_route,
    push_edit_snapshot,
    recompute_and_finalize_plan,
    recompute_route as _recompute_route,
    refresh_plan_totals,
    reset_plan_edits,
    resolve_route,
    route_display_label,
    slice_stop_freight,
    stamp_edit_history_meta,
    undo_plan_edit,
)

router = APIRouter(prefix="/api", tags=["move-stops"])


@router.post("/move-stops/{session_id}")
async def move_stops_endpoint(session_id: str, body: dict = Body(...)):
    payload = body or {}
    if payload.get("undo"):
        return await undo_plan_edit(session_id)
    if payload.get("reset_to_engine_solve"):
        return await reset_plan_edits(session_id)
    if payload.get("set_trailer_config"):
        target_rid = payload.get("from_route_id") or payload.get("route_id") or ""
        return await change_route_trailer(session_id, {
            "route_id": target_rid,
            "trailer_config": payload.get("set_trailer_config"),
        })

    try:
        sess = store.get(session_id)
    except KeyError:
        raise HTTPException(404, f"unknown session_id {session_id}")
    result = sess.get("result")
    if not result:
        raise HTTPException(400, "session has no result yet — run /api/optimize first")

    result_copy = result.model_copy(deep=True)
    bundle = sess["bundle"]
    open_mixing = getattr(bundle, "commodity_mixing_policy", "bulkhead") == "open"

    raw_from = str(payload.get("from_route_id") or "").strip()
    raw_to = str(payload.get("to_route_id") or "").strip()
    stop_code = str(payload.get("stop_location_code") or "").strip()
    stop_codes_raw = payload.get("stop_location_codes")
    move_all = bool(payload.get("move_all_stops"))
    target_index = payload.get("target_index")
    order_ids = payload.get("order_ids")
    split_cube = payload.get("split_cube")
    split_pallets = payload.get("split_pallets")
    split_weight = payload.get("split_weight_lbs")
    split_fraction = payload.get("split_fraction")
    new_trailer_config = payload.get("new_trailer_config")
    over_cube_reason = str(
        payload.get("acknowledge_over_cube_reason")
        or payload.get("over_cube_reason")
        or ""
    ).strip()

    has_partial = any(x is not None for x in (order_ids, split_cube, split_pallets, split_weight, split_fraction))

    if not raw_from or not raw_to:
        raise HTTPException(400, "from_route_id and to_route_id are required")

    src = resolve_route(result_copy.routes, raw_from)
    if src is None:
        raise HTTPException(404, f"from_route_id '{raw_from}' not found in current plan")
    from_id = src.route_id

    creating_new = raw_to == NEW_ROUTE_SENTINEL
    if creating_new:
        dst = make_new_route(result_copy, bundle, src, trailer_config=new_trailer_config)
        to_id = dst.route_id
    else:
        dst = resolve_route(result_copy.routes, raw_to)
        if dst is None:
            raise HTTPException(404, f"to_route_id '{raw_to}' not found in current plan")
        to_id = dst.route_id

    reorder = (not creating_new) and (from_id == to_id)

    if move_all:
        requested_codes = [s.location_code for s in src.stops]
    elif isinstance(stop_codes_raw, list) and stop_codes_raw:
        requested_codes = [str(c).strip() for c in stop_codes_raw if str(c).strip()]
    elif stop_code:
        requested_codes = [stop_code]
    else:
        raise HTTPException(
            400,
            "stop_location_code, stop_location_codes, or move_all_stops is required",
        )

    if reorder:
        if len(requested_codes) != 1 or has_partial or move_all:
            raise HTTPException(
                400,
                "Choose a different destination route (or '__new__') when splitting a stop or moving multiple stops.",
            )
        if not (isinstance(target_index, int) and not isinstance(target_index, bool)):
            raise HTTPException(400, "target_index is required to reorder stops on the same route")
    elif has_partial and len(requested_codes) != 1:
        raise HTTPException(400, "Partial order/cube splits apply to one stop at a time.")

    checked_routes = [src] if creating_new or reorder else [src, dst]
    if any(r.consolidated_set or r.linehaul_partner_route_id for r in checked_routes):
        raise HTTPException(409, "Replan yard-paired or consolidated loads before moving their stops.")
    if not creating_new and not open_mixing and src.temperature_group != dst.temperature_group:
        raise HTTPException(
            400,
            f"cannot move stops across temperature groups "
            f"({src.temperature_group} -> {dst.temperature_group}); "
            f"store-specific combo-list mode retains separate temperature groups.",
        )

    if not reorder:
        # Restore DC-ordered stops before cross-route moves so Butte relay
        # pre_relay_stops never resurrect stale stops later.
        clear_ids = {src.route_id} if creating_new else {src.route_id, dst.route_id}
        clear_relay_artifacts(result_copy, route_ids=clear_ids)

    missing_stops = [
        code for code in requested_codes
        if not any(s.location_code == code for s in src.stops)
    ]
    if missing_stops:
        raise HTTPException(
            404,
            f"stop '{missing_stops[0]}' not found on route {from_id}. "
            f"Stops on that route: {[s.location_code for s in src.stops]}",
        )

    if reorder:
        code = requested_codes[0]
        stop = next(s for s in src.stops if s.location_code == code)
        old_index = src.stops.index(stop)
        src.stops.remove(stop)
        insert_at = max(0, min(target_index, len(src.stops)))
        if insert_at == old_index:
            stamp_edit_history_meta(sess["result"], sess)
            return {
                "session_id": session_id,
                "moved_stop": code,
                "moved_stops": [code],
                "from_route_id": from_id,
                "to_route_id": to_id,
                "reordered": False,
                "partial": False,
                "merged": False,
                "created_route": False,
                "target_index": old_index,
                "paired_route_ids": sorted(sess.get("paired_route_ids") or set()),
                "result": sess["result"].model_dump(),
            }
        push_edit_snapshot(sess, f"Reordered {code} on {route_display_label(src)}")
        src.stops.insert(insert_at, stop.model_copy(deep=True))
        action_desc = f"moved {code} to stop {insert_at + 1} on {route_display_label(src)}"
        edited = [src]
        reordered = [src]
        merged_any = False
        final_idx = insert_at
    else:
        if creating_new and move_all and not has_partial:
            raise HTTPException(
                400,
                "Moving every stop onto a new route leaves the source empty; change the route's trailer equipment instead.",
            )
        summary_target = f"new {dst.trailer_config} route" if creating_new else route_display_label(dst)
        if has_partial:
            code = requested_codes[0]
            stop = next(s for s in src.stops if s.location_code == code)
            moved_piece, kept_piece = slice_stop_freight(
                stop,
                order_ids=order_ids if isinstance(order_ids, list) else None,
                split_cube=float(split_cube) if split_cube is not None else None,
                split_pallets=float(split_pallets) if split_pallets is not None else None,
                split_weight_lbs=float(split_weight) if split_weight is not None else None,
                split_fraction=float(split_fraction) if split_fraction is not None else None,
            )
            push_edit_snapshot(sess, f"Split {code} from {route_display_label(src)} to {summary_target}")
            stop_idx = src.stops.index(stop)
            if kept_piece is None:
                src.stops.pop(stop_idx)
                has_partial = False
            else:
                src.stops[stop_idx] = kept_piece
            if creating_new:
                result_copy.routes.append(dst)
            _, merged_any, final_idx = coalesce_stop_into_route(dst, moved_piece, target_index=target_index)
            if has_partial:
                action_desc = (
                    f"moved {moved_piece.cube_delivered:,.0f} cube / {moved_piece.weight_delivered_lbs:,.0f} lb "
                    f"of {code} from {route_display_label(src)} to {route_display_label(dst)}"
                )
            else:
                action_desc = (
                    f"{'merged' if merged_any else 'moved'} {code} from "
                    f"{route_display_label(src)} to {route_display_label(dst)}"
                )
        else:
            push_edit_snapshot(
                sess,
                f"Moved {', '.join(requested_codes[:3])}{'...' if len(requested_codes) > 3 else ''} "
                f"from {route_display_label(src)} to {summary_target}",
            )
            if creating_new:
                result_copy.routes.append(dst)
            merged_any = False
            final_idx = len(dst.stops)
            base_idx = (
                max(0, min(target_index, len(dst.stops)))
                if isinstance(target_index, int) and not isinstance(target_index, bool)
                else None
            )
            offset = 0
            for code in requested_codes:
                stop = next(s for s in src.stops if s.location_code == code)
                src.stops.remove(stop)
                ins_pos = (base_idx + offset) if base_idx is not None else None
                _, was_merged, final_idx = coalesce_stop_into_route(dst, stop, target_index=ins_pos)
                merged_any = merged_any or was_merged
                if not was_merged:
                    offset += 1
            if len(requested_codes) == 1:
                verb = "merged" if merged_any else "moved"
                action_desc = f"{verb} {requested_codes[0]} from {route_display_label(src)} to {route_display_label(dst)}"
            else:
                action_desc = (
                    f"moved {len(requested_codes)} stops ({', '.join(requested_codes[:4])}"
                    f"{', ...' if len(requested_codes) > 4 else ''}) from "
                    f"{route_display_label(src)} to {route_display_label(dst)}"
                )
        edited = [src, dst]
        reordered = []

    if over_cube_reason:
        acks: list[dict] = [
            a for a in (sess.get("acknowledgements") or [])
            if (str(a.get("route_id") or ""), str(a.get("code") or "")) != (dst.route_id, "CUBE_OVER_CAPACITY")
        ]
        acks.append({
            "route_id": dst.route_id,
            "code": "CUBE_OVER_CAPACITY",
            "reason": over_cube_reason,
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        })
        sess["acknowledgements"] = acks

    relay_result, _ = await recompute_and_finalize_plan(
        result_copy,
        sess,
        edited_routes=edited,
        reordered_routes=reordered,
        action_description=action_desc,
        count_as_manual_edit=True,
    )

    sess["result"] = result_copy
    if relay_result is None:
        sess.pop("relay_result", None)
    else:
        sess["relay_result"] = relay_result

    event_action = (
        "reorder_stop" if reorder
        else "split_stop" if has_partial
        else "move_stops" if len(requested_codes) > 1
        else "merge_stop" if merged_any
        else "move_stop"
    )
    plan_events.record(
        session_id, plan_events.ROUTER_EDIT, f"Manual edit: {action_desc}.",
        data={
            "action": event_action,
            "stop": requested_codes[0],
            "stops": requested_codes,
            "from_route": from_id,
            "to_route": dst.route_id,
            "created_route": creating_new,
            "partial": has_partial,
            "merged": merged_any,
            "position": final_idx + 1,
        },
        sess=sess,
    )
    store.save(session_id, sess)
    return {
        "session_id": session_id,
        "moved_stop": requested_codes[0],
        "moved_stops": requested_codes,
        "from_route_id": from_id,
        "to_route_id": dst.route_id,
        "reordered": reorder,
        "partial": has_partial,
        "merged": merged_any,
        "created_route": creating_new,
        "target_index": final_idx,
        "paired_route_ids": sorted(sess.get("paired_route_ids") or set()),
        "result": result_copy.model_dump(),
    }

