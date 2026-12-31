"""Several rounds of a study with one start. Part of ``/api/v1/research``; its switch and scopes hold here."""

from __future__ import annotations

from fastapi import APIRouter

from argus.api.v1.research_common import LabRoute

router = APIRouter(route_class=LabRoute)
