import asyncio
import json
import re
from datetime import datetime, timezone
from urllib.parse import unquote, urlparse

import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app import config, models, schemas
from app.ai_client import AIProviderError, ReviewSource, generate_assistant_review, generate_review, stream_review
from app.database import SessionLocal, get_db
from app.link_check import check_links, summarize
from app.manuscript import ManuscriptBundle, build_bundle, finalize
from app.security import get_current_review_assistant_user

router = APIRouter(prefix="/ai-reviews", tags=["AI reviews"])

HEARTBEAT_SECONDS = 10


async def _article_data(article_id: int) -> dict:
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.get(
                f"{config.ARTICLE_SERVICE_URL}/articles/internal/{article_id}/reviewer-detail",
                headers={"X-Service-Secret": config.SHARED_SERVICE_SECRET},
            )
        if response.status_code == 404:
            raise HTTPException(status_code=404, detail="Article not found")
        response.raise_for_status()
        return response.json()
    except HTTPException:
        raise
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=503, detail="Article service is unavailable") from exc


def _file_name(disposition: str) -> str:
    match = re.search(r"filename\*=(?:UTF-8'')?([^;]+)", disposition, re.I) or re.search(r'filename="?([^";]+)"?', disposition, re.I)
    return unquote(match.group(1).strip()) if match else ""


async def _manuscript_bundle(article: dict) -> ManuscriptBundle:
    raw_url = article.get("manuscript_file_url")
    if not raw_url:
        return finalize(ManuscriptBundle(warnings=["Файл рукописи не загружен"]))
    match = re.search(r"/files/([^/]+)", urlparse(raw_url).path)
    if not match:
        return finalize(ManuscriptBundle(warnings=["Не удалось определить файл рукописи"]))
    try:
        async with httpx.AsyncClient(timeout=60) as client:
            response = await client.get(f"{config.FILE_SERVICE_URL}/files/{match.group(1)}/download")
            response.raise_for_status()
    except httpx.HTTPError:
        return finalize(ManuscriptBundle(warnings=["Файловый сервис недоступен — анализ только по аннотации"]))
    return await asyncio.to_thread(
        build_bundle, response.content,
        content_type=response.headers.get("content-type", ""),
        file_name=_file_name(response.headers.get("content-disposition", "")),
    )


def _base_source(payload: schemas.AIReviewCreate, article: dict) -> ReviewSource:
    order = {"ru": ("ru", "kz", "en"), "kk": ("kz", "ru", "en"), "en": ("en", "ru", "kz")}[payload.language]
    pick = lambda prefix: next((article.get(f"{prefix}_{lang}") for lang in order if article.get(f"{prefix}_{lang}")), "")
    keywords = [
        kw.get(f"title_{order[0]}") or kw.get("title_ru") or kw.get("title_en") or kw.get("title_kz") or ""
        for kw in article.get("keywords") or []
    ]
    return ReviewSource(
        title=payload.title or pick("title"),
        abstract=payload.abstract or pick("abstract"),
        titles={lang: article[f"title_{lang}"] for lang in ("ru", "kz", "en") if article.get(f"title_{lang}")},
        abstracts={lang: article.get(f"abstract_{lang}") or "" for lang in ("ru", "kz", "en")} if article else {},
        keywords=[k for k in keywords if k],
        article_type=str(article.get("article_type") or ""),
        manuscript_text=payload.manuscript_text or "",
        instructions=payload.additional_instructions or "",
    )


async def _complete_source(source: ReviewSource, article: dict) -> ReviewSource:
    """Download and parse the manuscript, then check its references."""
    if source.manuscript_text:
        source.bundle = finalize(ManuscriptBundle(text=source.manuscript_text, file_kind="text"))
    elif article:
        source.bundle = await _manuscript_bundle(article)
    if config.AI_VERIFY_LINKS:
        source.links = await check_links(source.bundle.dois, source.bundle.links)
    return source


def _ensure_reviewable(source: ReviewSource, article: dict) -> None:
    if not (source.title.strip() or source.abstract.strip() or source.manuscript_text.strip() or article.get("manuscript_file_url")):
        raise HTTPException(status_code=422, detail="Article contains no text to review")


async def _process(review_id: int, source: ReviewSource, article: dict, language: str) -> None:
    db = SessionLocal()
    try:
        review = db.get(models.AIReview, review_id)
        if review is None:
            return
        try:
            await _complete_source(source, article)
            result = await generate_review(source, language)
            for field in ("review_text", "recommendation", "strengths", "weaknesses", "publication_recommendations", "scores"):
                setattr(review, field, result[field])
            review.status = models.ReviewStatus.completed.value
            review.model = config.AI_MODEL
        except AIProviderError as exc:
            review.status = models.ReviewStatus.failed.value
            review.error_message = str(exc)[:2000]
        review.completed_at = datetime.now(timezone.utc)
        db.commit()
    finally:
        db.close()


@router.post("", response_model=schemas.AIReviewOut, status_code=202)
async def create_ai_review(
    payload: schemas.AIReviewCreate,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    user: dict = Depends(get_current_review_assistant_user),
):
    article = await _article_data(payload.article_id) if payload.article_id else {}
    source = _base_source(payload, article)
    _ensure_reviewable(source, article)
    review = models.AIReview(
        article_id=payload.article_id, requested_by=user["user_id"], language=payload.language,
        title=source.title, status=models.ReviewStatus.processing.value,
    )
    db.add(review)
    db.commit()
    db.refresh(review)
    background_tasks.add_task(_process, review.id, source, article, payload.language)
    return review


def _event(kind: str, **data) -> str:
    return json.dumps({"type": kind, **data}, ensure_ascii=False, default=str) + "\n"


def _finish(review_id: int, *, text: str, error: str | None = None) -> None:
    session = SessionLocal()
    try:
        saved = session.get(models.AIReview, review_id)
        if saved is None:
            return
        saved.review_text = text or None
        saved.recommendation = None
        saved.status = models.ReviewStatus.failed.value if error else models.ReviewStatus.completed.value
        saved.error_message = error[:2000] if error else None
        saved.completed_at = datetime.now(timezone.utc)
        session.commit()
    finally:
        session.close()


@router.post("/stream")
async def create_streaming_ai_review(
    payload: schemas.AIReviewCreate,
    db: Session = Depends(get_db),
    user: dict = Depends(get_current_review_assistant_user),
):
    """Stream NDJSON events: started, stage, context, links, heartbeat, delta, completed | error."""
    article = await _article_data(payload.article_id) if payload.article_id else {}
    source = _base_source(payload, article)
    _ensure_reviewable(source, article)
    review = models.AIReview(article_id=payload.article_id, requested_by=user["user_id"], language=payload.language,
                             title=source.title, status=models.ReviewStatus.processing.value, model=config.AI_MODEL)
    db.add(review)
    db.commit()
    review_id = review.id
    queue: asyncio.Queue[str | None] = asyncio.Queue()
    chunks: list[str] = []

    async def produce() -> None:
        try:
            await queue.put(_event("stage", stage="extract", label="Извлекаем текст, таблицы, рисунки и графики"))
            if source.manuscript_text:
                source.bundle = finalize(ManuscriptBundle(text=source.manuscript_text, file_kind="text"))
            elif article:
                source.bundle = await _manuscript_bundle(article)
            await queue.put(_event("context", **source.bundle.summary()))

            if config.AI_VERIFY_LINKS and (source.bundle.dois or source.bundle.links):
                await queue.put(_event("stage", stage="links", label="Проверяем DOI и ссылки"))
                source.links = await check_links(source.bundle.dois, source.bundle.links)
                await queue.put(_event("links", **summarize(source.links)))

            if not source.has_content:
                raise AIProviderError("В статье нет текста для анализа")
            await queue.put(_event("stage", stage="analysis", label="ИИ читает рукопись и готовит анализ"))
            started_writing = False
            async for delta in stream_review(source, payload.language):
                if not started_writing:
                    started_writing = True
                    await queue.put(_event("stage", stage="writing", label="Пишем анализ"))
                chunks.append(delta)
                await queue.put(_event("delta", text=delta))
            await asyncio.to_thread(_finish, review_id, text="".join(chunks))
            await queue.put(_event("completed", review_id=review_id, recommendation=None))
        except asyncio.CancelledError:
            await asyncio.to_thread(_finish, review_id, text="".join(chunks), error="Прервано пользователем")
            raise
        except Exception as exc:
            message = str(exc) or exc.__class__.__name__
            await asyncio.to_thread(_finish, review_id, text="".join(chunks), error=message)
            await queue.put(_event("error", message=message))
        finally:
            await queue.put(None)

    async def events():
        yield _event("started", review_id=review_id, model=config.AI_MODEL)
        task = asyncio.create_task(produce())
        try:
            while True:
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=HEARTBEAT_SECONDS)
                except asyncio.TimeoutError:
                    yield _event("heartbeat")
                    continue
                if item is None:
                    break
                yield item
        finally:
            if not task.done():
                task.cancel()

    return StreamingResponse(events(), media_type="application/x-ndjson", headers={"X-Accel-Buffering": "no", "Cache-Control": "no-cache"})


@router.post("/assistant", response_model=schemas.ReviewAssistantResult)
async def create_review_assistant_result(
    payload: schemas.AIReviewCreate,
    user: dict = Depends(get_current_review_assistant_user),
):
    article = await _article_data(payload.article_id) if payload.article_id else {}
    source = _base_source(payload, article)
    _ensure_reviewable(source, article)
    await _complete_source(source, article)
    try:
        return await generate_assistant_review(source, payload.language)
    except AIProviderError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("", response_model=list[schemas.AIReviewOut])
def list_ai_reviews(
    limit: int = Query(default=20, ge=1, le=100),
    article_id: int | None = Query(default=None, gt=0),
    db: Session = Depends(get_db),
    user: dict = Depends(get_current_review_assistant_user),
):
    query = db.query(models.AIReview)
    if article_id is not None:
        query = query.filter(models.AIReview.article_id == article_id)
    if "admin" not in user["roles"]:
        query = query.filter(models.AIReview.requested_by == user["user_id"])
    return query.order_by(models.AIReview.created_at.desc()).limit(limit).all()


@router.get("/{review_id}", response_model=schemas.AIReviewOut)
def get_ai_review(
    review_id: int,
    db: Session = Depends(get_db),
    user: dict = Depends(get_current_review_assistant_user),
):
    review = db.get(models.AIReview, review_id)
    if review is None:
        raise HTTPException(status_code=404, detail="AI review not found")
    if review.requested_by != user["user_id"] and "admin" not in user["roles"]:
        raise HTTPException(status_code=403, detail="Access denied")
    return review
