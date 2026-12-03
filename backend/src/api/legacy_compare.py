"""POST /api/legacy-compare/{session_id}: the legacy router's routing set against the session's plan.

SLC: the router uploads the Routed Order Summary Legacy Router produced for the same board and gets back, in one read-only
answer, routes and trailers by area, the loads that break a limit the plan enforces, the stores each side splits, the
loads that match a plan route store for store, the freight check and both plans' miles on one basis (see
``src/legacy_compare.py``).

Denver: Legacy Router routes Grocery, Mix and Frozen as separate batches and sends one file for each, a routed CSV or a
Routed Order Detail workbook (the two hold the same routes, so a batch is uploaded once, in either layout). The router
uploads the batches the session plans and gets back how full each side's trucks are, what the difference costs on one
basis, the limits the legacy router's routes break, the stores each side splits and the freight check (see
``src/denver_compare.py``).

Either way the upload is read in memory and not kept; the plan, its matrix and the session are not touched, and no
plan event is recorded (nothing about the plan changed).
"""
from __future__ import annotations

from fastapi import APIRouter, File, HTTPException, UploadFile
from starlette.concurrency import run_in_threadpool

from ..dc_profiles import profile_for_bundle
from ..denver_compare import compare_denver
from ..parser.routed_denver import parse_denver_routed
from ..parser.routed_summary_xlsx import RoutedSummary, parse_routed_summary
from ..legacy_compare import compare_with_plan
from ..state import store
from .staffing import staffing_basis

router = APIRouter(prefix="/api/legacy-compare", tags=["legacy-compare"])

MAX_SUMMARY_BYTES = 5 * 1024 * 1024
MAX_DENVER_FILES = 3  # one file for each batch: Grocery, Mix and Frozen
_XLSX_MAGIC = b"PK"  # an .xlsx is a zip archive


async def _read(upload: UploadFile) -> bytes:
    data = await upload.read(MAX_SUMMARY_BYTES + 1)
    if len(data) > MAX_SUMMARY_BYTES:
        raise HTTPException(413, f"Each file is limited to {MAX_SUMMARY_BYTES // (1024 * 1024)} MB.")
    return data


@router.post("/{session_id}")
async def compare_with_legacy(session_id: str, summary: list[UploadFile] = File(...)) -> dict:
    try:
        sess = store.get(session_id)
    except KeyError:
        raise HTTPException(404, "unknown session")
    plan = sess.get("result")
    if plan is None:
        raise HTTPException(409, "run Parse + Optimize first; there is no plan to compare")

    if profile_for_bundle(sess["bundle"]).id == "denver":
        return await _compare_denver(session_id, sess, plan, summary)

    if len(summary) != 1:
        raise HTTPException(422, "Upload one Routed Order Summary (.xlsx).")
    upload = summary[0]
    data = await _read(upload)
    if not data.startswith(_XLSX_MAGIC):
        raise HTTPException(422, "That file is not an Excel workbook. Upload the legacy router's Routed Order Summary (.xlsx).")

    def parse_and_compare() -> dict:
        try:
            parsed = parse_routed_summary(data)
        except Exception as error:  # noqa: BLE001 - any unreadable workbook is the router's file problem, not ours
            raise HTTPException(
                422, "That workbook is not a Routed Order Summary: it needs a RoutedOrderSummary sheet.",
            ) from error
        if not parsed.routes:
            raise HTTPException(422, "No loads were found in that workbook. Upload the legacy router's Routed Order Summary.")
        return compare_with_plan(
            parsed, plan=plan, bundle=sess["bundle"], locations=sess["locations"], matrix=sess.get("cost_matrix"),
            staffing=staffing_basis(sess),
        )

    result = await run_in_threadpool(parse_and_compare)
    return {"session_id": session_id, "file_name": upload.filename, **result}


def _one_file_per_batch(parsed_files: list[tuple[str, RoutedSummary]]) -> None:
    """Refuse two files that would put the same routes into the comparison twice.

    A batch is one file. A batch's routed CSV and its Routed Order Detail hold the same routes, so choosing both (or one
    file twice) would double every figure while the page still read as a normal comparison. Route numbers are unique
    within a day, so a route found in two files also catches two days' files that share a batch's numbers.
    """
    batches: dict[str, int] = {}
    routes: dict[str, int] = {}
    names = [name for name, _ in parsed_files]
    for index, (name, summary) in enumerate(parsed_files):
        batch = next((route.batch for route in summary.routes if route.batch), None)
        if batch in batches:
            raise HTTPException(
                422,
                f"{names[batches[batch]]} and {name} are both {batch.capitalize()} batch files. Upload one file for each batch: "
                "the routed CSV or the Routed Order Detail, not both.",
            )
        if batch:
            batches[batch] = index
        for route in summary.routes:
            first = routes.setdefault(route.route_id, index)
            if first != index:
                raise HTTPException(
                    422,
                    f"Route {route.route_id} is in both {names[first]} and {name}. Upload one file for each batch of one routing day.",
                )


async def _compare_denver(session_id: str, sess: dict, plan, uploads: list[UploadFile]) -> dict:
    if len(uploads) > MAX_DENVER_FILES:
        raise HTTPException(422, f"Upload at most {MAX_DENVER_FILES} files, one for each Legacy Router batch.")
    blobs = [(upload.filename or "Legacy Router file", await _read(upload)) for upload in uploads]

    def parse_and_compare() -> dict:
        parsed_files: list[tuple[str, RoutedSummary]] = []
        for name, data in blobs:
            try:
                parsed = parse_denver_routed(data, name)
            except Exception as error:  # noqa: BLE001 - an unreadable file is the router's file problem, not ours
                raise HTTPException(
                    422,
                    f"{name} is not a Legacy Router Denver routed file. Upload the routed CSV (Route, Location1, Cube, Weight ...) "
                    "or the Routed Order Detail workbook for a batch.",
                ) from error
            if not parsed.routes:
                raise HTTPException(422, f"No routes were found in {name}.")
            parsed_files.append((name, parsed))
        _one_file_per_batch(parsed_files)
        return compare_denver(
            [parsed for _, parsed in parsed_files], plan=plan, bundle=sess["bundle"], locations=sess["locations"],
            matrix=sess.get("cost_matrix"),
        )

    result = await run_in_threadpool(parse_and_compare)
    names = [name for name, _ in blobs]
    return {"session_id": session_id, "file_name": ", ".join(names), "file_names": names, **result}
