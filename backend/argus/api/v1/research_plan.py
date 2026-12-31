"""A study's plan as one YAML file. Part of ``/api/v1/research``, whose switch and scopes hold here too."""

from __future__ import annotations

from fastapi import APIRouter

from argus.api.v1.research_common import LabRoute

router = APIRouter(route_class=LabRoute)
