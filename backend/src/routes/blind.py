from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from src.cache import write_allowed
from src.enums import Role
from src.errors import Problem
from src.schemas.blind import (
    BlindGroupInput,
    BlindGroupItem,
    BlindRelease,
    RegistrationItem,
    WindowRegistrationInput,
)
from src.security import current_user, require
from src.services import blind


router = APIRouter(prefix="/blind-groups", tags=["Grouped blind trials"])


@router.post("", response_model=BlindGroupItem, status_code=201)
def create_group(data: BlindGroupInput, user=Depends(require(Role.ANALYST))):
    if not write_allowed(f"blind-group:{user['id']}", 20):
        raise Problem(429, "blind_quota_reached", "Blind trial quota reached.")
    return blind.create_group(data, user["id"])


@router.post("/windows", response_model=RegistrationItem, status_code=202)
def register_window(data: WindowRegistrationInput, user=Depends(require(Role.ANALYST))):
    if not write_allowed(f"blind-window:{user['id']}", 40):
        raise Problem(429, "blind_quota_reached", "Blind trial quota reached.")
    return blind.register_window(data, user["id"])


@router.post("/{group_id}/unseal", response_model=BlindGroupItem)
def unseal(group_id: UUID, user=Depends(require(Role.ANALYST))):
    return blind.unseal(group_id, user["id"])


@router.get("", response_model=list[BlindGroupItem])
def list_groups(
    dataset_id: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    return blind.list_groups(dataset_id, limit, offset, _user["id"])


@router.get("/{group_id}", response_model=BlindGroupItem)
def group_detail(group_id: UUID, _user=Depends(current_user)):
    return blind.group_detail(group_id, _user["id"])


@router.get("/windows/{registration_id}", response_model=RegistrationItem)
def registration_detail(registration_id: UUID, _user=Depends(current_user)):
    return blind.registration_detail(registration_id, _user["id"])


@router.get("/{group_id}/release", response_model=BlindRelease)
def release(group_id: UUID, user=Depends(require(Role.REVIEWER))):
    return blind.release(group_id, user["id"])
