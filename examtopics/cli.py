"""Command line entry point.

Without arguments the scraper asks interactively (as before). With ``--provider`` and
``--exam`` it runs unattended, e.g. from another program:

    examtopics-scraper --provider microsoft --exam SC-300 --output-dir out --cache-dir cache

Exit codes: 0 complete, 1 error, 2 partial result (some pages failed or the listing
scan was incomplete), 3 nothing found.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import List, Optional

from tqdm import tqdm

from .cache import HtmlCache
from .fast_scanner import FastDiscussionScanner
from .http_client import SHARED_COORDINATOR, HttpFetcher, RateLimitError, ScanIncomplete
from .matching import build_page_numbers, display_slug, extract_topic_question, normalize_provider
from .output import write_grouped_links_to_file, write_questions_to_json, write_questions_to_txt
from .question_parser import parse_question_page
from .settings import (
    DEFAULT_CACHE_DIR,
    DEFAULT_CACHE_TTL_SECONDS,
    DEFAULT_DELAY_RANGE,
    DEFAULT_LIST_CACHE_TTL_SECONDS,
    DEFAULT_REQUEST_WORKERS,
    DEFAULT_RETRIES,
    DEFAULT_TIMEOUT_MS,
)

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_PARTIAL = 2
EXIT_NOTHING = 3


class StatusFile:
    """Machine-readable progress (JSON), rewritten atomically; no-op without a path."""

    def __init__(self, path: Optional[str], provider: str, exam: str):
        self.path = Path(path) if path else None
        self.data = {"provider": provider, "exam": exam, "phase": "starting", "pid": os.getpid(),
                     "started_at": time.time(), "updated_at": time.time()}
        self.write()

    def update(self, **values):
        self.data.update(values)
        self.data["updated_at"] = time.time()
        self.write()

    def write(self):
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)


# ----------------------------------------------------------------------- helpers


def build_fetcher(cache: Optional[HtmlCache]) -> HttpFetcher:
    # A TTL of 0 means: do not reuse cached pages, but still store the fresh ones.
    return HttpFetcher(
        timeout=DEFAULT_TIMEOUT_MS // 1000,
        retries=DEFAULT_RETRIES,
        cache=cache,
        refresh_cache=cache is not None and cache.ttl_seconds <= 0,
        coordinator=SHARED_COORDINATOR,
    )


def scan_discussion_links(provider: str, exam_code: str, list_cache: HtmlCache,
                          browser_fallback: bool = True, status: Optional[StatusFile] = None
                          ) -> List[str]:
    def progress(done, total, links):
        if status is not None:
            status.update(phase="links", pages_done=done, pages_total=total, links=links)

    try:
        scanner = FastDiscussionScanner(provider, build_fetcher(list_cache),
                                        delay_range=DEFAULT_DELAY_RANGE)
        total_pages = scanner.get_num_pages()
        page_numbers = build_page_numbers(total_pages, 1, None, None)
        print(f"\nScanning Pages: {page_numbers[0]}-{page_numbers[-1]} ({len(page_numbers)} pages)")
        progress(0, len(page_numbers), 0)
        return scanner.scan(page_numbers, exam_code, workers=DEFAULT_REQUEST_WORKERS,
                            on_progress=progress)
    except ScanIncomplete:
        raise
    except Exception as exc:
        if not browser_fallback:
            raise
        print(f"Fast scan failed; falling back to Camoufox: {exc}")

    from .browser_scraper import CamoufoxScraper

    if status is not None:
        status.update(phase="links-browser")
    with CamoufoxScraper(
        provider,
        headless=True,
        timeout_ms=DEFAULT_TIMEOUT_MS,
        retries=DEFAULT_RETRIES,
        delay_range=DEFAULT_DELAY_RANGE,
        coordinator=SHARED_COORDINATOR,
    ) as scraper:
        total_pages = scraper.get_num_pages()
        page_numbers = build_page_numbers(total_pages, 1, None, None)
        print(f"\nScanning Pages: {page_numbers[0]}-{page_numbers[-1]} ({len(page_numbers)} pages)")
        return scraper.get_discussion_links(page_numbers, exam_code)


def output_base(output_dir: Path, exam_code: str) -> Path:
    return output_dir / display_slug(exam_code).upper()


# --------------------------------------------------------------------------- run


def run(provider: str, exam_code: str, *, mode: str = "questions", output_dir: str = ".",
        cache_dir: str = DEFAULT_CACHE_DIR, list_cache_hours: Optional[float] = None,
        page_cache_hours: Optional[float] = None, browser_fallback: bool = True,
        continue_incomplete: bool = False, status_file: Optional[str] = None) -> int:
    provider = normalize_provider(provider)
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    base = output_base(out, exam_code)
    list_ttl = DEFAULT_LIST_CACHE_TTL_SECONDS if list_cache_hours is None else list_cache_hours * 3600
    page_ttl = DEFAULT_CACHE_TTL_SECONDS if page_cache_hours is None else page_cache_hours * 3600
    # HtmlCache treats ttl <= 0 as "never expires"; here 0 means "reload" (see build_fetcher).
    list_cache = HtmlCache(Path(cache_dir), max(0, int(list_ttl)))
    page_cache = HtmlCache(Path(cache_dir), max(0, int(page_ttl)))
    status = StatusFile(status_file, provider, exam_code)

    # ---- listing phase
    incomplete = False
    try:
        links = scan_discussion_links(provider, exam_code, list_cache, browser_fallback, status)
    except ScanIncomplete as exc:
        incomplete = True
        links = exc.links
        remaining = exc.not_attempted if exc.not_attempted is not None else "unknown"
        print(f"\nIncomplete listing scan: {exc}")
        print(f"Pages: completed={exc.completed}, failed={exc.failed}, not attempted={remaining}")
        status.update(scan_incomplete=True, pages_failed=exc.failed)
        if links:
            write_grouped_links_to_file(f"{base} dumps.partial.txt", links)
            print(f"Saved {len(links)} collected links; scan is NOT complete.")
    except Exception as exc:
        print(f"Listing scan failed: {exc}")
        status.update(phase="failed", error=str(exc))
        return EXIT_ERROR

    links = sorted(links, key=extract_topic_question)
    status.update(links=len(links))

    if mode == "links":
        if not links:
            status.update(phase="done", result="nothing")
            print("No links found.")
            return EXIT_NOTHING
        name = f"{base} dumps.partial.txt" if incomplete else f"{base} dumps.txt"
        write_grouped_links_to_file(name, links)
        status.update(phase="done", result="partial" if incomplete else "complete", output=name)
        return EXIT_PARTIAL if incomplete else EXIT_OK

    if incomplete and not continue_incomplete:
        print("Question phase not attempted because the listing scan is incomplete "
              "(use --continue-incomplete to fetch the links found so far).")
        status.update(phase="done", result="partial", questions_done=0)
        return EXIT_PARTIAL
    if not links:
        print("No links found.")
        status.update(phase="done", result="nothing")
        return EXIT_NOTHING

    # ---- question phase
    print(f"\nFound {len(links)} links. Fetching question pages...")
    fetcher = build_fetcher(page_cache)
    questions = []
    failed = 0
    status.update(phase="questions", questions_total=len(links), questions_done=0,
                  questions_failed=0)
    with tqdm(total=len(links), desc="Fetching Questions", unit="q") as pbar:
        for url in links:
            stop = False
            try:
                html = fetcher.fetch_html(url)
                questions.append(parse_question_page(html, url=url))
            except RateLimitError as exc:
                failed += 1
                tqdm.write(f"Stopping question phase: {exc}")
                stop = True
            except Exception as exc:
                failed += 1
                tqdm.write(f"✗ {url} — {exc}")
            pbar.update(1)
            status.update(questions_done=len(questions) + failed, questions_failed=failed)
            if stop:
                break

    not_attempted = len(links) - len(questions) - failed
    partial = incomplete or failed > 0 or not_attempted > 0
    print(f"\nQuestions: completed={len(questions)}, failed={failed}, not attempted={not_attempted}")
    if not questions:
        print("No questions saved; existing question outputs were left unchanged.")
        status.update(phase="done", result="nothing")
        return EXIT_NOTHING if not partial else EXIT_PARTIAL
    stem = f"{base} partial" if partial else str(base)
    if partial:
        write_grouped_links_to_file(f"{base} dumps.partial.txt", links)
    txt_file, json_file = f"{stem} questions.txt", f"{stem} questions.json"
    write_questions_to_txt(txt_file, questions)
    write_questions_to_json(json_file, questions)
    print(f"\n{'Partial output:' if partial else 'Done!'} {len(questions)} questions saved.")
    print(f"  → {txt_file}\n  → {json_file}")
    status.update(phase="done", result="partial" if partial else "complete", output=json_file,
                  questions=len(questions))
    return EXIT_PARTIAL if partial else EXIT_OK


# ------------------------------------------------------------------- interactive


def prompt_required(prompt: str) -> str:
    while True:
        value = input(prompt).strip()
        if value:
            return value
        print("[ERROR] Value is required.\n")


def interactive() -> int:
    print()
    print("=" * 60)
    print("  ExamTopics Scraper")
    print("=" * 60)
    print()
    while True:
        print("Choose option:")
        print("  1. Scrape links only")
        print("  2. Scrape + fetch questions (student-friendly output)")
        print("  3. Exit")
        print()
        choice = input("Enter choice [2]: ").strip() or "2"
        if choice in ("1", "2"):
            break
        if choice == "3":
            return EXIT_OK
        print("Invalid choice.\n")
    provider = prompt_required("Provider (e.g. amazon, microsoft, servicenow): ")
    exam_code = prompt_required("Exam code (e.g. AIF-C01, CSA, aws-devops-engineer): ")
    return run(provider, exam_code, mode="links" if choice == "1" else "questions")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="examtopics-scraper",
        description="Scrape ExamTopics discussions of one exam. Without arguments: interactive.",
    )
    p.add_argument("--provider", help="e.g. microsoft, amazon, servicenow")
    p.add_argument("--exam", help="exam code, e.g. SC-300")
    p.add_argument("--mode", choices=("questions", "links"), default="questions")
    p.add_argument("--output-dir", default=".", help="where the result files are written")
    p.add_argument("--cache-dir", default=DEFAULT_CACHE_DIR, help="HTML cache directory")
    p.add_argument("--list-cache-hours", type=float, default=None,
                   help=f"reuse cached listing pages this long "
                        f"(default {DEFAULT_LIST_CACHE_TTL_SECONDS // 3600} h; "
                        "saves the long listing phase for further exams of the same provider; "
                        "0 = reload all listing pages)")
    p.add_argument("--page-cache-hours", type=float, default=None,
                   help=f"reuse cached question pages this long (default {DEFAULT_CACHE_TTL_SECONDS // 3600} h, "
                        "0 = reload)")
    p.add_argument("--no-browser-fallback", action="store_true",
                   help="do not fall back to Camoufox if the HTTP listing scan fails")
    p.add_argument("--continue-incomplete", action="store_true",
                   help="fetch questions even if some listing pages failed (result is partial)")
    p.add_argument("--status-file", help="write progress as JSON to this file")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        return interactive()
    args = build_parser().parse_args(argv)
    if not args.provider or not args.exam:
        build_parser().error("--provider and --exam are required (or run without arguments)")
    return run(args.provider, args.exam, mode=args.mode, output_dir=args.output_dir,
               cache_dir=args.cache_dir, list_cache_hours=args.list_cache_hours,
               page_cache_hours=args.page_cache_hours,
               browser_fallback=not args.no_browser_fallback,
               continue_incomplete=args.continue_incomplete, status_file=args.status_file)


if __name__ == "__main__":
    sys.exit(main())
