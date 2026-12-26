import uuid
from typing import Optional
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from models.database import get_db
from api.deps import get_current_user, require_roles
from models.schemas import APIResponse
from models.form import FormTemplate, FormSubmission, FormSubmissionEvent
from models.user import User

router = APIRouter()


@router.get("/forms/templates", response_model=APIResponse)
async def list_form_templates(
    category: Optional[str] = Query(None, description="表单分类: budget/expense/alert/analysis/pdca/report/cycle"),
    db: AsyncSession = Depends(get_db),
):
    try:
        stmt = select(FormTemplate)
        if category:
            stmt = stmt.where(FormTemplate.category == category)
        result = await db.execute(stmt)
        templates = result.scalars().all()
        data = [{c: getattr(r, c) for c in r.__table__.columns.keys()} for r in templates]
        return APIResponse(success=True, data=data)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/forms/templates/{form_code}", response_model=APIResponse)
async def get_form_template(
    form_code: str,
    db: AsyncSession = Depends(get_db),
):
    try:
        stmt = select(FormTemplate).where(FormTemplate.form_code == form_code)
        result = await db.execute(stmt)
        template = result.scalar_one_or_none()
        if template is None:
            raise HTTPException(status_code=404, detail=f"Form template {form_code} not found")
        data = {c: getattr(template, c) for c in template.__table__.columns.keys()}
        return APIResponse(success=True, data=data)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/forms/templates", response_model=APIResponse)
async def create_form_template(
    template_data: dict,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    require_roles(user, "admin")
    try:
        form_code = template_data.get("form_code")
        if not form_code:
            raise HTTPException(status_code=400, detail="form_code is required")
        stmt = select(FormTemplate).where(FormTemplate.form_code == form_code)
        result = await db.execute(stmt)
        existing = result.scalar_one_or_none()
        if existing:
            raise HTTPException(status_code=409, detail=f"Form template {form_code} already exists")
        template_id = template_data.get("id") or str(uuid.uuid4())[:64]
        template_data["id"] = template_id
        template = FormTemplate(**template_data)
        db.add(template)
        await db.flush()
        data = {c: getattr(template, c) for c in template.__table__.columns.keys()}
        return APIResponse(success=True, message="Form template created", data=data)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.put("/forms/templates/{form_code}", response_model=APIResponse)
async def update_form_template(
    form_code: str,
    update_data: dict,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    require_roles(user, "admin")
    try:
        stmt = select(FormTemplate).where(FormTemplate.form_code == form_code)
        result = await db.execute(stmt)
        template = result.scalar_one_or_none()
        if template is None:
            raise HTTPException(status_code=404, detail=f"Form template {form_code} not found")
        for key, value in update_data.items():
            if hasattr(template, key) and key not in ("id", "form_code"):
                setattr(template, key, value)
        await db.flush()
        data = {c: getattr(template, c) for c in template.__table__.columns.keys()}
        return APIResponse(success=True, message="Form template updated", data=data)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


def _serialize(row):
    return {column: getattr(row, column) for column in row.__table__.columns.keys()}


def _scope(user: User):
    own = FormSubmission.submitter_id == user.user_id
    if user.role in {"admin", "cfo"}:
        return select(FormSubmission)
    if user.role == "finance_bp" and user.center_id:
        return select(FormSubmission).where(or_(own, FormSubmission.org_id == user.center_id))
    return select(FormSubmission).where(own)


async def _submission(db, user, submission_id, *, lock=False):
    stmt = _scope(user).where(FormSubmission.submission_id == submission_id)
    if lock:
        stmt = stmt.with_for_update()
    row = await db.scalar(stmt)
    if row is None:
        raise HTTPException(404, "未找到表单记录")
    return row


async def _validate_fields(db, form_code, values):
    template = await db.scalar(select(FormTemplate).where(
        FormTemplate.form_code == form_code,
        FormTemplate.is_active.is_(True),
    ))
    if template is None:
        raise HTTPException(404, "找不到可填报的模板")
    if not isinstance(values, dict):
        raise HTTPException(422, "请填写表单字段")
    required = []
    for field in template.fields or []:
        if isinstance(field, str):
            required.append(field)
        elif isinstance(field, dict) and field.get("required"):
            required.append(field.get("key") or field.get("name") or field.get("label"))
    missing = [
        key for key in required
        if not key or values.get(key) is None or not str(values[key]).strip() or values[key] in ([], {})
    ]
    if missing:
        raise HTTPException(422, "请填写必填项：" + "、".join(key or "未配置字段" for key in missing))
    return template


@router.post("/forms/submissions", response_model=APIResponse)
async def submit_form(
    submission_data: dict,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if not user.center_id:
        raise HTTPException(403, "账号缺少中心归属")
    values = submission_data.get("field_values")
    template = await _validate_fields(db, submission_data.get("form_code"), values)
    identifier = uuid.uuid4().hex
    submission = FormSubmission(
        id=identifier,
        submission_id=f"SUB-{identifier}",
        form_code=template.form_code,
        form_name=template.form_name,
        submitter_id=user.user_id,
        submitter_name=user.display_name,
        org_id=user.center_id,
        field_values=values,
    )
    db.add(submission)
    db.add(FormSubmissionEvent(
        submission_id=submission.submission_id, actor_id=user.user_id, action="提交", field_values=values,
    ))
    await db.flush()
    return APIResponse(success=True, data=_serialize(submission))


@router.get("/forms/submissions", response_model=APIResponse)
async def list_form_submissions(
    form_code: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    org_id: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    stmt = _scope(user)
    for column, value in (
        (FormSubmission.form_code, form_code), (FormSubmission.status, status), (FormSubmission.org_id, org_id),
    ):
        if value:
            stmt = stmt.where(column == value)
    rows = await db.scalars(stmt.order_by(FormSubmission.submitted_at.desc(), FormSubmission.id))
    return APIResponse(success=True, data=[_serialize(row) for row in rows])


@router.get("/forms/submissions/{submission_id}", response_model=APIResponse)
async def get_form_submission(
    submission_id: str,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    row = await _submission(db, user, submission_id)
    events = await db.scalars(select(FormSubmissionEvent).where(
        FormSubmissionEvent.submission_id == submission_id,
    ).order_by(FormSubmissionEvent.id))
    return APIResponse(success=True, data={**_serialize(row), "history": [_serialize(event) for event in events]})


@router.post("/forms/submissions/{submission_id}/review", response_model=APIResponse)
async def review_form_submission(
    submission_id: str,
    body: dict,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    require_roles(user, "admin", "cfo", "finance_bp")
    row = await _submission(db, user, submission_id, lock=True)
    if row.submitter_id == user.user_id:
        raise HTTPException(403, "不能审核本人提交的表单")
    if row.status != "已提交":
        raise HTTPException(409, "当前表单状态不能审核")
    action = body.get("action")
    comment = body.get("comment", "")
    if action not in ("通过", "退回") or not isinstance(comment, str) or (action == "退回" and not comment.strip()):
        raise HTTPException(422, "请指定审核结果，退回时须注明原因")
    row.status = "已审核" if action == "通过" else "已驳回"
    row.reviewer_id = user.user_id
    row.review_comment = comment.strip()
    row.reviewed_at = datetime.now()
    db.add(FormSubmissionEvent(
        submission_id=submission_id, actor_id=user.user_id, action=action, comment=row.review_comment,
    ))
    await db.flush()
    return APIResponse(success=True, data=_serialize(row))


@router.post("/forms/submissions/{submission_id}/resubmit", response_model=APIResponse)
async def resubmit_form(
    submission_id: str,
    body: dict,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    row = await _submission(db, user, submission_id, lock=True)
    if row.submitter_id != user.user_id:
        raise HTTPException(403, "仅提交人可以修改")
    if row.status != "已驳回":
        raise HTTPException(409, "仅退回的表单可以重新提交")
    values = body.get("field_values")
    await _validate_fields(db, row.form_code, values)
    row.field_values = values
    row.status = "已提交"
    row.submitted_at = datetime.now()
    row.review_comment = ""
    row.reviewer_id = ""
    row.reviewed_at = None
    db.add(FormSubmissionEvent(
        submission_id=submission_id, actor_id=user.user_id, action="重新提交", field_values=values,
    ))
    await db.flush()
    return APIResponse(success=True, data=_serialize(row))
