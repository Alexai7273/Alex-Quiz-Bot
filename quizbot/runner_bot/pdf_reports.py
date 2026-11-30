"""Quiz report PDF/HTML rendering.
AI solutions are generated only when explicitly requested by /aiset.
Normal /pdf and quiz-result reports remain AI-free.
"""

from __future__ import annotations

import html as _html_mod
import logging
import os
import re
import time
import asyncio
from datetime import datetime
from typing import Any, Literal, Optional

from quizbot.shared import config

logger = logging.getLogger(__name__)

PdfStyle = Literal["classic", "modern"]

CREATOR_LINE = "Created by: @Alex_Aditya(साधना).tg"

_SECTION_COLORS = [
    "#FF6B6B", "#4ECDC4", "#45B7D1", "#96CEB4", "#FFEAA7",
    "#DDA0DD", "#98D8C8", "#F7DC6F", "#BB8FCE", "#85C1E9",
]


# ══════════════════════════════════════════════════════════════════════
# DEPRECATED — AI SOLUTION HELPERS (kept only for reuse by /aiset)
# ══════════════════════════════════════════════════════════════════════

def _strip_answer_letter_from_text(text: str, correct_letters: str) -> str:
    if not text:
        return text
    lines = text.split("\n")
    cleaned = []
    for ln in lines:
        stripped = ln.strip().lower()
        if stripped.startswith("✔") and "correct answer" in stripped:
            continue
        if stripped.startswith("correct answer"):
            continue
        if stripped.startswith("✅") and "correct answer" in stripped:
            continue
        cleaned.append(ln)
    return "\n".join(cleaned).strip()


def _build_prompt(question: str, options: list[str], correct_letters: str, language_hint: str) -> tuple[str, str]:
    opts_lines = "\n".join(f"   {chr(65 + i)}) {opt}" for i, opt in enumerate(options))
    correct_letter = correct_letters.split(",")[0].strip().upper()
    correct_idx = ord(correct_letter[0]) - 65 if correct_letter else 0
    correct_text = options[correct_idx] if 0 <= correct_idx < len(options) else ""

    if language_hint == "Hindi":
        prompt = (
            f"तुम एक experienced Indian competitive exam teacher हो. "
            f"नीचे दिए question का solution लिखो.\n\n"
            f"Question: {question}\n\nOptions:\n{opts_lines}\n\n"
            f"सही उत्तर: {correct_letter}) {correct_text}\n\nSolution:"
        )
        system_msg = "You are a friendly Indian competitive-exam teacher."
    else:
        prompt = (
            f"You are an experienced Indian competitive exam teacher. "
            f"Write the solution for this question.\n\nQuestion: {question}\n\n"
            f"Options:\n{opts_lines}\n\nCorrect Answer: {correct_letter}) {correct_text}\n\nSolution:"
        )
        system_msg = "You are a friendly Indian competitive-exam teacher."
    return system_msg, prompt


def _clean_ai_text(text: str, correct_letters: str) -> str:
    if not text:
        return ""
    text = re.sub(r"</?b>", "", text, flags=re.IGNORECASE)
    text = re.sub(r"</?strong>", "", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "", text)
    text = _strip_answer_letter_from_text(text, correct_letters)
    return text.strip()


def _format_ai_solution_html(ai_text: str) -> str:
    if not ai_text or not ai_text.strip():
        return ""
    text = re.sub(r"<[^>]+>", "", ai_text)
    text = _escape_html(text)
    paragraphs = [p.strip() for p in text.split("\n") if p.strip()]
    if not paragraphs:
        return ""
    return f'<div class="ai-paragraph">{" ".join(paragraphs)}</div>'


# ══════════════════════════════════════════════════════════════════════
# HTML / MATH HELPERS
# ══════════════════════════════════════════════════════════════════════

def _render_math_in_html(text: str) -> str:
    try:
        import latex2mathml.converter as _lc
    except ImportError:
        return text

    def _display(m: re.Match) -> str:
        try:
            ml = _lc.convert(m.group(1).strip())
            return ml.replace("<math>", '<math display="block">', 1)
        except Exception:
            return m.group(0)

    def _inline(m: re.Match) -> str:
        try:
            return _lc.convert(m.group(1).strip())
        except Exception:
            return m.group(0)

    text = re.sub(r"\$\$([\s\S]+?)\$\$", _display, text)
    text = re.sub(r"(?<!\$)\$(?!\$)([^$\n]+?)(?<!\$)\$(?!\$)", _inline, text)
    return text


def _escape_html(text: str) -> str:
    return (
        text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        .replace('"', "&quot;").replace("'", "&#39;")
    )


def _safe_html(text: str, render_math: bool = True) -> str:
    if render_math and ("$$" in text or "$" in text):
        rendered = _render_math_in_html(text)
        parts = re.split(r"(<math[\s\S]*?</math>)", rendered)
        escaped = []
        for part in parts:
            if part.startswith("<math"):
                escaped.append(part)
            else:
                escaped.append(part.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("\n", "<br>"))
        return "".join(escaped)
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("\n", "<br>")


def _build_section_map(sections: Optional[list[dict]]) -> dict[int, str]:
    section_map: dict[int, str] = {}
    if not sections:
        return section_map
    for sec in sections:
        sec_name = sec.get("name", "")
        q_indices = sec.get("question_indices", [])
        if not q_indices and "start" in sec and "end" in sec:
            q_indices = list(range(sec["start"], sec["end"] + 1))
        for qi in q_indices:
            section_map[int(qi)] = sec_name
    return section_map


def _strip_leading_number(text: str) -> str:
    if not text:
        return text
    return re.sub(r"^\s*(?:Q(?:uestion)?\s*[\.\-:]?\s*|प्र(?:श्न)?\s*[\.\-:]?\s*)?\d+\s*[\.\)\-:]\s*", "", text, count=1, flags=re.IGNORECASE)


def _detect_language(text: str) -> str:
    if not text:
        return "English"
    devanagari = sum(1 for ch in text if "\u0900" <= ch <= "\u097F")
    total_letters = sum(1 for ch in text if ch.isalpha())
    if total_letters == 0:
        return "English"
    return "Hindi" if (devanagari / max(total_letters, 1)) > 0.3 else "English"


# ══════════════════════════════════════════════════════════════════════
# PRACTICE SHEET BUILDER
# ══════════════════════════════════════════════════════════════════════

def _build_practice_sheet_html(
    questions: list[dict],
    session_polls: dict,
    sections: Optional[list[dict]],
    shuffle_options: bool,
    style: PdfStyle,
    use_ai: bool = False,
    progress_callback=None,
) -> tuple[str, list[tuple[int, str]], list[dict], dict[int, str]]:
    import random
    section_map = _build_section_map(sections)
    questions_html = ""
    answer_key: list[tuple[int, str]] = []
    solutions: list[dict] = []
    ai_solutions_raw: dict[int, str] = {}
    ai_jobs: list[dict] = []
    polls_list = sorted(session_polls.items(), key=lambda x: x[1].get("question_index", 0))
    letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    last_section = None
    display_num = 0

    logger.info("📊 PDF Report → %d questions, AI solutions %s", len(polls_list), "ENABLED" if use_ai else "DISABLED")

    for i, (_poll_id, pdata) in enumerate(polls_list):
        q_idx = pdata.get("question_index", i)
        if q_idx < 0 or q_idx >= len(questions):
            logger.warning("⚠️  Skipping poll %s — invalid question_index=%s", _poll_id, q_idx)
            continue
        q = questions[q_idx]
        display_num += 1

        sec_name = section_map.get(q_idx, "")
        if sec_name and sec_name != last_section:
            last_section = sec_name
            safe_sec = sec_name.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            questions_html += f'<div class="section-banner">\U0001F4C2 {safe_sec}</div>'

        orig_options = list(q.get("options") or [])
        orig_options = [str(o) for o in orig_options if str(o).strip()]
        has_options = len(orig_options) > 0

        orig_correct_id = q.get("correct_option_id", 0)
        raw_correct_ids = orig_correct_id if isinstance(orig_correct_id, list) else [orig_correct_id]
        try:
            raw_correct_ids = [int(c) for c in raw_correct_ids]
        except Exception:
            raw_correct_ids = [0]

        if has_options:
            if shuffle_options:
                idx_list = list(range(len(orig_options)))
                random.shuffle(idx_list)
                shuffled_options = [orig_options[k] for k in idx_list]
                old_to_new = {old: new for new, old in enumerate(idx_list)}
                correct_ids_final = [old_to_new[c] for c in raw_correct_ids if c in old_to_new]
            else:
                shuffled_options = orig_options
                correct_ids_final = [c for c in raw_correct_ids if 0 <= c < len(orig_options)]
        else:
            shuffled_options = []
            correct_ids_final = []
        has_answer = len(correct_ids_final) > 0

        raw_q_text = str(q.get("question", "")).strip()
        clean_q_text = _strip_leading_number(raw_q_text)

        if shuffled_options:
            lengths = [len(f"({letters[j].lower()}) {str(o)}") for j, o in enumerate(shuffled_options)]
            max_opt_len = max(lengths, default=0)
        else:
            max_opt_len = 0

        if max_opt_len <= 12:
            grid_cls = "opt-grid-4"
        elif max_opt_len <= 35:
            grid_cls = "opt-grid-2"
        else:
            grid_cls = "opt-grid-1"

        opts_html = "".join(
            f'<div class="opt-item">({letters[j].lower()}) {_safe_html(str(opt))}</div>'
            for j, opt in enumerate(shuffled_options)
        )

        if has_answer:
            correct_letters = ",".join(letters[c].lower() for c in correct_ids_final if 0 <= c < len(letters))
            if correct_letters:
                answer_key.append((display_num, correct_letters))
            else:
                correct_letters = ""
                has_answer = False
        else:
            correct_letters = ""

        options_for_solution = [
            {"letter": letters[j], "text": _safe_html(str(opt)), "is_correct": j in correct_ids_final}
            for j, opt in enumerate(shuffled_options)
        ]

        manual_expl = str(q.get("explanation", "")).strip()
        if manual_expl.lower() in ("none", "null", "n/a", "-", ""):
            manual_expl = ""

        ai_text = ""
        if use_ai and has_answer and has_options:
            ai_jobs.append({
                "num": display_num,
                "question": clean_q_text,
                "options": shuffled_options,
                "correct_letters": correct_letters,
                "correct_text": ", ".join(str(shuffled_options[c]) for c in correct_ids_final if 0 <= c < len(shuffled_options)),
            })

        solutions.append({
            "num": display_num,
            "question": _safe_html(clean_q_text),
            "options": options_for_solution,
            "correct_letters": correct_letters,
            "has_options": has_options,
            "has_answer": has_answer,
            "explanation": _safe_html(manual_expl) if manual_expl else "",
            "reference": _safe_html(str(q.get("reply_text", "")).strip()) if q.get("reply_text") else "",
            "ai_solution": "",
        })

        safe_q = _safe_html(clean_q_text)
        question_line = f'<div class="qs-question"><span class="qs-num">{display_num}.</span> {safe_q}</div>'

        if has_options:
            questions_html += f'<div class="qs-item">{question_line}<div class="qs-options {grid_cls}">{opts_html}</div></div>'
        else:
            questions_html += f'<div class="qs-item qs-item-note">{question_line}</div>'

    if use_ai and ai_jobs:
        if not config.GEMINI_API_KEY and not config.POLLINATIONS_API_KEY:
            logger.error("/aiset requested but neither GEMINI_API_KEY nor POLLINATIONS_API_KEY is configured")
            generated = [""] * len(ai_jobs)
        else:
            generated = asyncio.run(_generate_ai_solutions(ai_jobs))
        for job_index, (job, solution_text) in enumerate(zip(ai_jobs, generated), start=1):
            if solution_text:
                ai_solutions_raw[job["num"]] = solution_text
                target = next((x for x in solutions if x["num"] == job["num"]), None)
                if target is not None:
                    target["ai_solution"] = _safe_html(solution_text)
            if progress_callback:
                progress_callback(job_index, len(ai_jobs), sum(bool(x) for x in generated[:job_index]), job["num"], bool(solution_text))

    return questions_html, answer_key, solutions, ai_solutions_raw


async def _generate_ai_solutions(jobs: list[dict]) -> list[str]:
    """Generate PDF explanations with Gemini Free Tier first, Pollinations fallback.

    A provider error is never returned as solution text. Requests are capped at
    four concurrent jobs and each question falls back independently.
    """
    import aiohttp

    timeout = aiohttp.ClientTimeout(total=90, connect=20)
    semaphore = asyncio.Semaphore(4)
    results = [""] * len(jobs)

    async def one(index: int, job: dict, session: aiohttp.ClientSession) -> None:
        opts = "\n".join(f"{chr(65+i)}) {option}" for i, option in enumerate(job["options"]))
        is_hindi = _detect_language(job["question"] + " " + " ".join(job["options"])) == "Hindi"
        if is_hindi:
            instruction = "आप भारतीय प्रतियोगी परीक्षाओं के अनुभवी शिक्षक हैं। प्रश्न का सही और स्पष्ट चरण-दर-चरण समाधान सरल हिंदी में दें। दिए गए सही उत्तर को आधार बनाएं। केवल समाधान लिखें।"
        else:
            instruction = "You are an experienced Indian competitive-exam teacher. Explain the supplied question accurately and clearly, step by step, using the supplied correct answer. Return only the explanation."
        prompt = (f"Question: {job['question']}\n\nOptions:\n{opts}\n\n"
                  f"Correct answer: {job['correct_letters']} — {job['correct_text']}\n\n"
                  "Write a useful explanation suitable for a PDF study guide.")
        async with semaphore:
            # Gemini Free Tier is the primary provider.
            if config.GEMINI_API_KEY:
                payload = {
                    "system_instruction": {"parts": [{"text": instruction}]},
                    "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                    "generationConfig": {"temperature": 0.25, "maxOutputTokens": 700},
                }
                for attempt in range(2):
                    try:
                        async with session.post(config.GEMINI_URL, json=payload, headers={
                            "x-goog-api-key": config.GEMINI_API_KEY,
                            "Content-Type": "application/json",
                        }) as response:
                            data = await response.json(content_type=None)
                            if response.status == 200:
                                candidates = data.get("candidates") or []
                                parts = candidates[0].get("content", {}).get("parts", []) if candidates else []
                                content = "\n".join(str(part.get("text", "")) for part in parts if isinstance(part, dict)).strip()
                                if content and "top-up" not in content.lower() and "paid balance" not in content.lower():
                                    results[index] = content
                                    return
                                logger.warning("Gemini returned empty/non-solution content for Q%s", job["num"])
                                break
                            logger.warning("Gemini solution Q%s failed (%s): %s", job["num"], response.status, str(data)[:250])
                            if response.status not in (429, 500, 502, 503, 504) or attempt == 1:
                                break
                    except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                        logger.warning("Gemini solution Q%s request error: %s", job["num"], exc)
                        if attempt == 1:
                            break
                    await asyncio.sleep(1.5 * (attempt + 1))

            # Pollinations is an optional fallback; do not leak its error text into the PDF.
            if config.POLLINATIONS_API_KEY:
                payload = {"model": config.POLLINATIONS_MODEL, "messages": [
                    {"role": "system", "content": instruction},
                    {"role": "user", "content": prompt},
                ], "temperature": 0.25, "max_tokens": 700, "stream": False}
                for attempt in range(2):
                    try:
                        async with session.post(config.POLLINATIONS_URL, json=payload, headers={
                            "Authorization": f"Bearer {config.POLLINATIONS_API_KEY}",
                            "Content-Type": "application/json",
                        }) as response:
                            data = await response.json(content_type=None)
                            if response.status == 200:
                                content = data.get("choices", [{}])[0].get("message", {}).get("content", "")
                                if isinstance(content, list):
                                    content = "\n".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
                                content = str(content).strip()
                                if content and "top-up" not in content.lower() and "paid balance" not in content.lower():
                                    results[index] = content
                                    return
                            else:
                                logger.warning("Pollinations fallback Q%s failed (%s): %s", job["num"], response.status, str(data)[:250])
                                if response.status not in (429, 500, 502, 503, 504) or attempt == 1:
                                    break
                    except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                        logger.warning("Pollinations fallback Q%s request error: %s", job["num"], exc)
                        if attempt == 1:
                            break
                    await asyncio.sleep(1.5 * (attempt + 1))

    async with aiohttp.ClientSession(timeout=timeout) as session:
        await asyncio.gather(*(one(i, job, session) for i, job in enumerate(jobs)))
    return results
