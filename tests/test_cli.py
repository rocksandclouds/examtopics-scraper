import json

import pytest

from examtopics import cli
from examtopics.fast_scanner import FastDiscussionScanner
from examtopics.http_client import PageNotFound, ScanIncomplete

LINKS = [
    "https://www.examtopics.com/discussions/microsoft/view/2-exam-sc-300-topic-1-question-2-discussion/",
    "https://www.examtopics.com/discussions/microsoft/view/1-exam-sc-300-topic-1-question-1-discussion/",
]


class FakeFetcher:
    def __init__(self, fail=()):
        self.fail = set(fail)

    def fetch_html(self, url, **kw):
        if url in self.fail:
            raise RuntimeError("boom")
        return "<html></html>"


@pytest.fixture
def patched(monkeypatch):
    state = {"links": list(LINKS), "incomplete": False, "fail": ()}

    def scan(provider, exam, cache, fallback, status):
        if state["incomplete"]:
            raise ScanIncomplete("x", links=state["links"], completed=1, failed=1)
        return list(state["links"])

    monkeypatch.setattr(cli, "scan_discussion_links", scan)
    monkeypatch.setattr(cli, "build_fetcher", lambda cache: FakeFetcher(state["fail"]))
    monkeypatch.setattr(cli, "parse_question_page", lambda html, url: {"url": url})
    return state


def test_complete_run(tmp_path, patched):
    status = tmp_path / "status.json"
    code = cli.main(["--provider", "microsoft", "--exam", "SC-300", "--output-dir",
                     str(tmp_path), "--cache-dir", str(tmp_path / "c"), "--status-file", str(status)])
    assert code == cli.EXIT_OK
    data = json.loads((tmp_path / "SC-300 questions.json").read_text())
    assert [q["url"] for q in data] == sorted(LINKS, key=cli.extract_topic_question)
    st = json.loads(status.read_text())
    assert st["result"] == "complete" and st["questions"] == 2


def test_failed_question_is_partial(tmp_path, patched):
    patched["fail"] = {LINKS[0]}
    code = cli.run("microsoft", "SC-300", output_dir=str(tmp_path), cache_dir=str(tmp_path / "c"))
    assert code == cli.EXIT_PARTIAL
    assert (tmp_path / "SC-300 partial questions.json").exists()
    assert not (tmp_path / "SC-300 questions.json").exists()


def test_incomplete_scan(tmp_path, patched):
    patched["incomplete"] = True
    code = cli.run("microsoft", "SC-300", output_dir=str(tmp_path), cache_dir=str(tmp_path / "c"))
    assert code == cli.EXIT_PARTIAL
    assert not list(tmp_path.glob("*questions.json"))
    code = cli.run("microsoft", "SC-300", output_dir=str(tmp_path), cache_dir=str(tmp_path / "c"),
                   continue_incomplete=True)
    assert code == cli.EXIT_PARTIAL
    assert (tmp_path / "SC-300 partial questions.json").exists()


def test_nothing_found(tmp_path, patched):
    patched["links"] = []
    code = cli.run("microsoft", "SC-300", output_dir=str(tmp_path), cache_dir=str(tmp_path / "c"))
    assert code == cli.EXIT_NOTHING


def test_links_mode(tmp_path, patched):
    code = cli.run("microsoft", "SC-300", mode="links", output_dir=str(tmp_path),
                   cache_dir=str(tmp_path / "c"))
    assert code == cli.EXIT_OK
    assert (tmp_path / "SC-300 dumps.txt").exists()


def test_missing_args_errors():
    with pytest.raises(SystemExit):
        cli.main(["--provider", "microsoft"])


def test_scanner_skips_404_pages():
    class Fetcher:
        def fetch_html(self, url, **kw):
            if url.endswith("/3/"):
                raise PageNotFound(url)
            return ('<div class="discussion-row"><a class="discussion-link" href="/discussions/'
                    'microsoft/view/1-exam-sc-300-topic-1-question-1-discussion/">'
                    'Exam SC-300 topic 1 question 1 discussion</a></div>')

    scanner = FastDiscussionScanner("microsoft", Fetcher(), delay_range=(0, 0))
    seen = []
    links = scanner.scan([1, 2, 3], "SC-300", workers=1, on_progress=lambda *a: seen.append(a))
    assert scanner.missing_pages == [3]
    assert seen[-1][:2] == (3, 3)
    assert isinstance(links, list)


def test_zero_ttl_means_refresh(tmp_path):
    from examtopics.cache import HtmlCache

    assert cli.build_fetcher(HtmlCache(tmp_path, 0)).refresh_cache is True
    assert cli.build_fetcher(HtmlCache(tmp_path, 3600)).refresh_cache is False
