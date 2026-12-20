"""Cooperative stop between batches of a coordinated dEQP run.

The launcher sets MTK_DEQP_PAUSE only for its four workers. A retry or
standalone run never needs to clear or update that shared marker.
"""

import json
import os
from pathlib import Path


def paused():
    path = os.environ.get("MTK_DEQP_PAUSE")
    return bool(path and Path(path).exists())


def request_pause(case, reason):
    path = os.environ.get("MTK_DEQP_PAUSE")
    if not path:
        return
    try:
        with Path(path).open("x") as out:
            json.dump(dict(case=case, reason=reason), out)
    except FileExistsError:
        pass  # The first worker already signalled the others.


def gles_issue(row):
    if row["cross"] == "DriverTiming":
        return False
    if row["cross"] == "NoReference":
        return not (
            row["reference"] == "NoReadback"
            and row["pvr_to_mtk_result"] == "MissingReplayReadback"
            and row["mtk_to_pvr_result"] == "MissingCaptureReadback"
        )
    return row["cross"] != "Both" or row["reference"] != "Comparable"
