"""出行提醒助手路由：清单查询（幂等生成/同步天气）、自定义物品、勾选已准备、删除自定义项。

权限：仅已成交的机票委托单可用；按资源归属校验（匿名 401 / 非本人 404 / 管理员放行）。
"""

from __future__ import annotations

from collections.abc import Callable

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator

from app.api.deps import AuthContext, get_auth, get_runtime, load_owned_order
from app.runtime import Runtime
from app.services.reminder_assistant import ReminderAssistantError

router = APIRouter(prefix="/orders", tags=["reminders"])


class AddReminderItemRequest(BaseModel):
    title: str = Field(min_length=1, max_length=40)
    note: str = Field(default="", max_length=120)

    @field_validator("title")
    @classmethod
    def _clean_title(cls, value: str) -> str:
        cleaned = " ".join(value.split())
        if not cleaned:
            raise ValueError("物品名称不能为空")
        return cleaned

    @field_validator("note")
    @classmethod
    def _clean_note(cls, value: str) -> str:
        return " ".join(value.split())


class UpdateReminderItemRequest(BaseModel):
    done: bool


def _run(action: Callable[[], dict]) -> dict:
    """统一错误映射：LookupError -> 404；ReminderAssistantError -> 409。"""
    try:
        return {"reminder": action()}
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ReminderAssistantError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/{order_id}/reminders")
def get_reminders(
    order_id: int,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """已成交机票单的出行清单：首次访问自动生成，之后幂等同步天气项。"""
    load_owned_order(rt, order_id, auth)
    return _run(lambda: rt.reminder_assistant.get_reminder_payload(order_id))


@router.post("/{order_id}/reminders/items")
def add_reminder_item(
    order_id: int,
    body: AddReminderItemRequest,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """添加自定义物品（重复名称 / 超过 20 项返回 409）。"""
    load_owned_order(rt, order_id, auth)
    return _run(lambda: rt.reminder_assistant.add_item(order_id, body.title, body.note))


@router.patch("/{order_id}/reminders/items/{item_id}")
def update_reminder_item(
    order_id: int,
    item_id: int,
    body: UpdateReminderItemRequest,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """勾选 / 取消「已准备」。"""
    load_owned_order(rt, order_id, auth)
    return _run(lambda: rt.reminder_assistant.set_item_done(order_id, item_id, body.done))


@router.delete("/{order_id}/reminders/items/{item_id}")
def delete_reminder_item(
    order_id: int,
    item_id: int,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """删除自定义物品（系统生成的提醒项不可删除，只能勾选已准备）。"""
    load_owned_order(rt, order_id, auth)
    return _run(lambda: rt.reminder_assistant.delete_item(order_id, item_id))
