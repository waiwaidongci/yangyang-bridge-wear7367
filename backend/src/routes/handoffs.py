from uuid import UUID

from fastapi import APIRouter, Depends

from src.domain.contract import RESOURCE
from src.enums import Role
from src.principal import current_user, require
from src.schemas.handoffs import HandoffItem
from src.services import handoffs


router = APIRouter(tags=["Handoffs"])


@router.get("/handoffs/{handoff_id}", response_model=HandoffItem)
def handoff_detail(handoff_id: UUID, _user=Depends(current_user)):
    return handoffs.detail(handoff_id)


@router.get(f"/{RESOURCE}/{{dataset_id}}/handoff/history", response_model=list[HandoffItem])
def handoff_history(dataset_id: UUID, _user=Depends(require(Role.REVIEWER))):
    """Current and withdrawn handoffs for a batch (reviewer audit view)."""
    return handoffs.history(dataset_id)


@router.get(f"/{RESOURCE}/{{dataset_id}}/handoff", response_model=HandoffItem)
def current_handoff(dataset_id: UUID, _user=Depends(current_user)):
    """The single operative (current) handoff for a batch."""
    return handoffs.current(dataset_id)
