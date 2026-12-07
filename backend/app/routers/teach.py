from __future__ import annotations

from fastapi import APIRouter, Body

from app.services import teach as t

router = APIRouter()


@router.get("/示教台")
def teach_station():
    return t.teach_station()


@router.get("/示教出界口")
def teach_port_get():
    return t.get_port()


@router.post("/示教出界口")
def teach_port_set(body: dict = Body(...)):
    mode = body.get("mode") or body.get("档") or body.get("口档")
    return t.set_port(str(mode))


@router.post("/点动手/teach-over-jia")
def teach_over_jia(body: dict = Body(...)):
    return t.run_teach_over(
        str(body.get("axis_id", "J3")),
        float(body["target"]),
        body.get("speed"),
    )


@router.get("/示教对读")
def teach_cross_read():
    return t.cross_read()


@router.get("/示教账")
def teach_accounts():
    return t.list_accounts()
