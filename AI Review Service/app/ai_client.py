import base64
import json
from dataclasses import dataclass, field

import httpx

from app import config
from app.link_check import LinkResult, to_prompt
from app.manuscript import ManuscriptBundle


class AIProviderError(RuntimeError):
    pass


LANGUAGE_NAMES = {"ru": "русском", "kk": "казахском", "en": "английском"}
LANGUAGE_NAMES_EN = {"ru": "Russian", "kk": "Kazakh", "en": "English"}


@dataclass
class ReviewSource:
    """Everything known about the manuscript, ready to be shown to the model."""

    title: str = ""
    abstract: str = ""
    abstracts: dict[str, str] = field(default_factory=dict)
    titles: dict[str, str] = field(default_factory=dict)
    keywords: list[str] = field(default_factory=list)
    article_type: str = ""
    manuscript_text: str = ""  # text pasted by the user instead of a file
    bundle: ManuscriptBundle = field(default_factory=ManuscriptBundle)
    links: list[LinkResult] = field(default_factory=list)
    instructions: str = ""

    @property
    def has_content(self) -> bool:
        return any(v.strip() for v in (self.title, self.abstract, self.manuscript_text, self.bundle.text)) or self.bundle.pdf_bytes is not None

    @property
    def abstract_only(self) -> bool:
        return not (self.manuscript_text.strip() or self.bundle.text.strip() or self.bundle.pdf_bytes)


SYSTEM_PROMPT = """You are an exacting but constructive academic peer reviewer.
Evaluate only the submitted material, including its tables, figures, charts and references;
do not invent facts, citations, experiments, or results.
Return valid JSON only, matching this schema:
{
  "review_text": "detailed review",
  "recommendation": "accept|minor_revision|major_revision|reject",
  "strengths": ["..."],
  "weaknesses": ["..."],
  "publication_recommendations": ["specific actionable change"],
  "scores": {"novelty": 1, "methodology": 1, "clarity": 1, "significance": 1, "reproducibility": 1}
}
Every score must be an integer from 1 to 5. Distinguish missing evidence from negative evidence.
State that the assessment is preliminary when only an abstract is supplied."""

STREAM_SYSTEM_PROMPT = """Ты — опытный научный рецензент и помощник рецензента журнала. Ты готовишь
черновик экспертного анализа рукописи, который рецензент-человек проверит, отредактирует и
перенесёт в форму рецензии. Окончательное решение принимает рецензент.

ЧТО ТЕБЕ ПЕРЕДАНО
- Метаданные статьи, аннотации и ключевые слова.
- Полный текст рукописи: таблицы в Markdown с метками [[Таблица N]], места рисунков с метками
  [[Рисунок N]], данные встроенных диаграмм [[Диаграмма N]] (тип, оси, ряды значений).
- Изображения рисунков и графиков (каждому предшествует подпись с его меткой) или PDF-файл
  целиком — тогда смотри страницы как они свёрстаны, включая рисунки, формулы и таблицы.
- Автоматически извлечённый список литературы и результаты проверки DOI и URL
  (Crossref/doi.org и доступность адресов).

КАК РАБОТАТЬ
- Прочитай всё, включая таблицы, рисунки и графики. Сверяй числа в тексте с таблицами и
  графиками, проверяй подписи, оси, единицы измерения, легенды, нумерацию, наличие ссылок на
  каждую таблицу и рисунок в тексте, соответствие выводов данным, арифметику (суммы, проценты,
  средние), статистику (размер выборки, критерии, p-значения, доверительные интервалы).
- По библиографии: соответствие ссылок в тексте списку литературы, актуальность (доля работ
  последних 5–10 лет), полнота оформления, найденные/ненайденные DOI, совпадение названий из
  Crossref с указанными в списке, нерабочие ссылки. Помечай как «не найден» только то, что
  отмечено в результатах проверки; «не удалось проверить» — не ошибка автора.
- Ссылайся на конкретные места: «Таблица 2», «Рисунок 3», «раздел 2.1», «с. 5», цитируй
  короткие фрагменты. Без общих фраз.
- Не выдумывай факты, источники, данные или результаты. Если чего-то нет в материале,
  так и напиши и укажи, что рецензенту проверить вручную. Если доступна только аннотация,
  в начале явно предупреди, что анализ предварительный.

ФОРМАТ ОТВЕТА — строго Markdown, разделы строго в этом порядке. Каждый раздел начинается
отдельной строкой заголовка ровно такого вида: `## [ключ] Название раздела`
(ключ — латиницей, как в списке; название — на языке рецензии):

## [overview] — 3–5 предложений: о чём работа, её тип, главный вклад, общее впечатление.
## [materials] — анализ таблиц, рисунков и графиков. Начни с Markdown-таблицы:
   | Объект | Что показывает | Согласованность с текстом | Замечания |
   по строке на каждую таблицу, рисунок и диаграмму. Затем — список конкретных проблем.
   Если таблиц и рисунков нет, так и напиши и оцени, нужны ли они.
## [references] — анализ списка литературы и проверки ссылок: количество источников,
   актуальность, оформление, проблемные DOI/URL (перечисли), несоответствия текст ↔ список.
## [importance_applicability] Важность, полезность и применимость идей, методов, технологий
## [novelty_application] Новое освещение, применение в отрасли
## [originality] Оригинальность идей, методов, решений и результатов
## [innovation_product] Новый процесс, услуга или продукт
## [results_significance] Изложение результатов, теоретическая и практическая значимость
## [coherence] Логичность, последовательность, связность изложения
## [style_quality] Научный стиль, языковые и стилистические нормы
## [editorial_compliance] Соответствие требованиям редакции (терминология, аннотации,
   ключевые слова, научный аппарат, оформление, библиография)

   Каждый из восьми критериев оформи так:
   Первая строка: `Оценка: N/5` (N — целое от 1 до 5; при нехватке данных — `Оценка: —`).
   Затем 2–5 предложений наблюдений со ссылками на конкретные места рукописи
   (включая таблицы, рисунки и источники, если они относятся к критерию).
   Затем ОДНА цитата-блок (строки начинаются с `> `) — готовая формулировка замечания
   для формы рецензии, 2–4 предложения, вежливо и по делу, без Markdown внутри.

## [strengths] — маркированный список сильных сторон.
## [questions] — нумерованный список вопросов и требований к автору, по важности.
## [recommendation] — итоговая рекомендация, ровно из трёх вариантов:
   `accept` (принять), `major_revision` (отправить на доработку) или `reject` (отклонить).
   Первая строка — только выбранный код в обратных кавычках, например: `major_revision`
   Затем ровно три пункта нумерованного списка (1., 2., 3.) — три главных довода,
   по одному предложению, от самого важного, со ссылкой на конкретные места рукописи.
   Выбирай вариант, согласованный с оценками критериев. Это лишь подсказка рецензенту.

Не добавляй других разделов, вступлений и заключений вне разделов."""

ASSISTANT_CRITERIA = (
    "importance_applicability", "novelty_application", "originality", "innovation_product",
    "results_significance", "coherence", "style_quality", "editorial_compliance",
)

ASSISTANT_SYSTEM_PROMPT = """Ты — помощник научного рецензента. Анализируй только переданный
материал, включая таблицы, рисунки, графики и список литературы; не выдумывай факты, источники,
эксперименты или результаты. Верни только JSON.
Для каждого критерия напиши краткое, конкретное наблюдение в 1–3 предложениях со ссылкой на
конкретные места (таблицы, рисунки, разделы). Если данных недостаточно, прямо напиши, что именно
рецензент должен проверить. Итоговая рекомендация — лишь подсказка рецензенту и должна иметь
одно из трёх значений: accept, major_revision, reject.
JSON должен содержать summary, recommendation и объект criteria ровно с восемью ключами:
importance_applicability, novelty_application, originality, innovation_product,
results_significance, coherence, style_quality, editorial_compliance."""


def build_context_text(source: ReviewSource, language: str) -> str:
    """The textual part of the request: metadata, manuscript, references, link check."""
    bundle = source.bundle
    sections = [f"Язык рецензии: {LANGUAGE_NAMES[language]} ({LANGUAGE_NAMES_EN[language]})."]

    meta = [f"Название: {source.title or '[не указано]'}"]
    for lang, title in source.titles.items():
        if title and title != source.title:
            meta.append(f"Название ({lang}): {title}")
    if source.article_type:
        meta.append(f"Тип статьи: {source.article_type}")
    meta.append(f"Ключевые слова: {', '.join(source.keywords) if source.keywords else '[не указаны]'}")
    if source.abstracts:
        for lang, text in source.abstracts.items():
            meta.append(f"Аннотация ({lang}): {text or '[отсутствует]'}")
    else:
        meta.append(f"Аннотация: {source.abstract or '[не указана]'}")
    sections.append("# Метаданные\n" + "\n".join(meta))

    stats = bundle.summary()
    facts = [
        f"Файл рукописи: {bundle.file_kind or 'нет'}" + (f", страниц: {bundle.pages}" if bundle.pages else ""),
        f"Слов в извлечённом тексте: {stats['words']}",
        f"Таблиц: {bundle.tables_count}, рисунков: {bundle.figures_count}, встроенных диаграмм: {bundle.charts_count}",
        f"Изображений передано модели: {len(bundle.images)}" + (", PDF приложен целиком" if bundle.pdf_bytes else ""),
        f"Записей в списке литературы: {len(bundle.references)}, DOI: {len(bundle.dois)}, URL: {len(bundle.links)}",
    ] + [f"Предупреждение: {w}" for w in bundle.warnings]
    sections.append("# Сведения о материалах (автоматически)\n" + "\n".join(facts))

    if source.abstract_only:
        sections.append("# Текст рукописи\n[Полный текст недоступен — анализ только по аннотации, он предварительный.]")
    else:
        text = source.manuscript_text.strip() or bundle.text
        budget = max(config.AI_MAX_INPUT_CHARS - sum(len(s) for s in sections) - 20000, 20000)
        if len(text) > budget:
            text = text[:budget] + "\n\n[…текст обрезан из-за ограничения объёма…]"
        note = "\n(Также приложен исходный PDF — сверяйся со страницами, рисунками и формулами в нём.)" if bundle.pdf_bytes else ""
        sections.append(f"# Текст рукописи{note}\n{text}")

    if bundle.references:
        refs = "\n".join(f"{i}. {r[:500]}" for i, r in enumerate(bundle.references, start=1))
        sections.append(f"# Список литературы (извлечён автоматически, {len(bundle.references)} записей)\n{refs}")
    sections.append("# Результаты автоматической проверки DOI и ссылок\n" + to_prompt(source.links))
    if source.instructions:
        sections.append(f"# Дополнительные указания редакции\n{source.instructions}")
    return "\n\n".join(sections)


def _data_url(mime: str, data: bytes) -> str:
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


def build_responses_content(source: ReviewSource, language: str) -> list[dict]:
    """Content parts for the Responses API: text, then the PDF or the figures."""
    parts: list[dict] = [{"type": "input_text", "text": build_context_text(source, language)}]
    bundle = source.bundle
    if bundle.pdf_bytes:
        parts.append({
            "type": "input_file",
            "filename": bundle.file_name or "manuscript.pdf",
            "file_data": _data_url("application/pdf", bundle.pdf_bytes),
        })
    for image in bundle.images:
        caption = f" — подпись: {image.caption}" if image.caption else ""
        parts.append({"type": "input_text", "text": f"[[{image.label}]]{caption}"})
        parts.append({"type": "input_image", "image_url": _data_url(image.mime, image.data), "detail": "high"})
    return parts


def build_chat_content(source: ReviewSource, language: str, tail: str = "") -> list[dict]:
    """The same material in Chat Completions format."""
    parts: list[dict] = [{"type": "text", "text": build_context_text(source, language) + tail}]
    bundle = source.bundle
    if bundle.pdf_bytes:
        parts.append({"type": "file", "file": {
            "filename": bundle.file_name or "manuscript.pdf",
            "file_data": _data_url("application/pdf", bundle.pdf_bytes),
        }})
    for image in bundle.images:
        caption = f" — подпись: {image.caption}" if image.caption else ""
        parts.append({"type": "text", "text": f"[[{image.label}]]{caption}"})
        parts.append({"type": "image_url", "image_url": {"url": _data_url(image.mime, image.data), "detail": "high"}})
    return parts


async def _chat_json(system_prompt: str, content: list[dict]) -> dict:
    if not config.AI_API_KEY:
        raise AIProviderError("AI_API_KEY/OPEN_AI_KEY is not configured")
    payload = {
        "model": config.AI_MODEL,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": content},
        ],
        "response_format": {"type": "json_object"},
    }
    try:
        async with httpx.AsyncClient(timeout=config.AI_TIMEOUT_SECONDS) as client:
            response = await client.post(
                f"{config.AI_API_URL.rstrip('/')}/chat/completions",
                headers={"Authorization": f"Bearer {config.AI_API_KEY}"},
                json=payload,
            )
            response.raise_for_status()
            return json.loads(response.json()["choices"][0]["message"]["content"])
    except httpx.HTTPStatusError as exc:
        raise AIProviderError(f"AI provider error {exc.response.status_code}: {exc.response.text[:500]}") from exc
    except (httpx.HTTPError, KeyError, IndexError, TypeError, json.JSONDecodeError) as exc:
        raise AIProviderError(f"AI provider request failed: {exc}") from exc


def _validate_assistant_result(data: dict) -> dict:
    criteria = data.get("criteria")
    if not isinstance(criteria, dict) or set(criteria) != set(ASSISTANT_CRITERIA):
        raise AIProviderError("AI returned an invalid criteria set")
    if not all(isinstance(criteria[key], str) and criteria[key].strip() for key in ASSISTANT_CRITERIA):
        raise AIProviderError("AI returned an empty criterion")
    if not isinstance(data.get("summary"), str) or not data["summary"].strip():
        raise AIProviderError("AI returned an empty summary")
    if data.get("recommendation") not in {"accept", "major_revision", "reject"}:
        raise AIProviderError("AI returned an invalid recommendation")
    return data


async def generate_assistant_review(source: ReviewSource, language: str) -> dict:
    tail = (
        "\n\nReturn: {\"criteria\": {all 8 required keys: short text}, "
        "\"summary\": \"short overall summary\", "
        "\"recommendation\": \"accept|major_revision|reject\"}."
    )
    return _validate_assistant_result(await _chat_json(ASSISTANT_SYSTEM_PROMPT, build_chat_content(source, language, tail)))


def _validate_result(data: dict) -> dict:
    allowed = {"accept", "minor_revision", "major_revision", "reject"}
    if data.get("recommendation") not in allowed:
        raise AIProviderError("AI returned an invalid publication recommendation")
    for key in ("review_text", "strengths", "weaknesses", "publication_recommendations", "scores"):
        if key not in data:
            raise AIProviderError(f"AI response is missing '{key}'")
    if not isinstance(data["review_text"], str) or not data["review_text"].strip():
        raise AIProviderError("AI returned an empty review")
    if not all(isinstance(data[key], list) for key in ("strengths", "weaknesses", "publication_recommendations")):
        raise AIProviderError("AI returned invalid review lists")
    expected_scores = {"novelty", "methodology", "clarity", "significance", "reproducibility"}
    if set(data["scores"]) != expected_scores or not all(isinstance(v, int) and 1 <= v <= 5 for v in data["scores"].values()):
        raise AIProviderError("AI returned invalid scores")
    return data


async def generate_review(source: ReviewSource, language: str) -> dict:
    return _validate_result(await _chat_json(SYSTEM_PROMPT, build_chat_content(source, language)))


async def stream_review(source: ReviewSource, language: str):
    """Yield text deltas of the structured review from the OpenAI Responses API."""
    if not config.AI_API_KEY:
        raise AIProviderError("AI_API_KEY/OPEN_AI_KEY is not configured")
    payload = {
        "model": config.AI_MODEL,
        "instructions": STREAM_SYSTEM_PROMPT,
        "input": [{"role": "user", "content": build_responses_content(source, language)}],
        "reasoning": {"effort": config.AI_REASONING_EFFORT},
        "text": {"verbosity": "high"},
        "stream": True,
        "store": False,
    }
    timeout = httpx.Timeout(connect=15.0, read=config.AI_STREAM_TIMEOUT_SECONDS, write=120.0, pool=15.0)
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            async with client.stream(
                "POST", f"{config.AI_API_URL.rstrip('/')}/responses",
                headers={"Authorization": f"Bearer {config.AI_API_KEY}", "Accept": "text/event-stream"},
                json=payload,
            ) as response:
                if response.status_code >= 400:
                    body = (await response.aread()).decode("utf-8", errors="replace")[:800]
                    raise AIProviderError(f"OpenAI error {response.status_code}: {body}")
                async for line in response.aiter_lines():
                    if not line.startswith("data: ") or line == "data: [DONE]":
                        continue
                    try:
                        event = json.loads(line[6:])
                    except json.JSONDecodeError:
                        continue
                    kind = event.get("type")
                    if kind == "response.output_text.delta" and event.get("delta"):
                        yield event["delta"]
                    elif kind in {"response.failed", "error"}:
                        error = (event.get("response") or {}).get("error") or event.get("error") or event
                        raise AIProviderError(f"OpenAI error: {error.get('message') if isinstance(error, dict) else error}")
                    elif kind == "response.incomplete":
                        reason = ((event.get("response") or {}).get("incomplete_details") or {}).get("reason")
                        raise AIProviderError(f"Ответ модели прерван: {reason or 'неизвестная причина'}")
    except httpx.HTTPError as exc:
        raise AIProviderError(f"OpenAI streaming failed: {exc.__class__.__name__}: {exc}") from exc
