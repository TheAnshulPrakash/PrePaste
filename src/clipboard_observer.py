import bisect
from collections import OrderedDict
from concurrent.futures import ProcessPoolExecutor, as_completed
import multiprocessing
import os
import queue
import re
import signal as py_signal
import sys
import threading
import time

from PySide6.QtCore import QThread, QTimer, Signal
from PySide6.QtWidgets import QApplication

from ui.notification.notification_bar import NotificationBar
from ui.notification.themes import DEFAULT_MENU_ITEMS

if getattr(sys, "frozen", False):
    BASE_DIR = sys._MEIPASS
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
MODEL_PATH = os.path.join(BASE_DIR, "en_core_web_sm-3.8.0")

DEBUG = os.environ.get("PREPASTE_DEBUG") == "1"
BLOCK_MAX_CHARS = 16000
BLOCK_SEP = "\n\n"
PRIORITY_EDGE_LINES = 200
CACHE_MAX_LINES = 25000
PARALLEL_MIN_BLOCKS = 2
WORKER_COUNT = min(4, max(1, (os.cpu_count() or 2) - 1))
MAX_UI_OPTIONS = 200
CLIPBOARD_RETRIES = 15
CLIPBOARD_RETRY_DELAY = 0.04

NER_ENTITIES = {"PERSON", "LOCATION", "ORGANIZATION", "NRP", "DATE_TIME"}

DIGIT_ENTITIES = {
    "PHONE_NUMBER",
    "CREDIT_CARD",
    "US_SSN",
    "US_BANK_NUMBER",
    "US_ITIN",
    "IP_ADDRESS",
    "IBAN_CODE",
    "IN_AADHAAR",
    "IN_PAN",
    "US_PASSPORT",
    "US_DRIVER_LICENSE",
    "CRYPTO",
    "MEDICAL_LICENSE",
    "UK_NHS",
    "AU_ABN",
    "AU_ACN",
    "AU_TFN",
    "AU_MEDICARE",
    "SG_NRIC_FIN",
}

FOUR_DIGITS_RE = re.compile(r"(?:\D*\d){4}")
ALPHA_RE = re.compile(r"[A-Za-z]")
ALNUM_RE = re.compile(r"[A-Za-z0-9]")

CREDENTIAL_SETTING_TO_ENTITY = {
    "OpenAI API key": "OPENAI",
    "Anthropic API key": "ANTHROPIC",
    "Hugging Face token": "HUGGINGFACE",
    "GitHub personal access token": "GITHUB_PAT",
    "Google API key": "GOOGLE_API",
    "Google OAuth token": "GOOGLE_OAUTH",
    "AWS access key ID": "AWS_ACCESS_KEY",
    "Stripe secret key": "STRIPE",
    "Slack token": "SLACK",
    "MongoDB connection URI": "MONGODB_URI",
    "Supabase JWT": "SUPABASE_JWT",
}

API_PATTERNS = {
    "OpenAI": re.compile(r"(?:sk-[a-zA-Z0-9]{48}|sk-proj-[a-zA-Z0-9_-]+)"),
    "Anthropic": re.compile(r"sk-ant-api03-[a-zA-Z0-9\-_]{90,100}"),
    "HuggingFace": re.compile(r"hf_[a-zA-Z0-9]{34}"),
    "GitHub_PAT": re.compile(r"ghp_[a-zA-Z0-9]{36}"),
    "Google_API": re.compile(r"AIza[0-9A-Za-z\-_]{35}"),
    "Google_OAuth": re.compile(r"ya29\.[0-9A-Za-z\-_]+"),
    "AWS_Access_Key": re.compile(
        r"(?:AKIA|ASIA|AGPA|AIDA|AROA|AIPA|ANPA|ANVA)[A-Z0-9]{16}"
    ),
    "Stripe": re.compile(r"[rs]k_(?:test|live)_[0-9a-zA-Z]{24}"),
    "Slack": re.compile(r"xox[baprs]-[0-9a-zA-Z]{10,48}"),
    "MongoDB_URI": re.compile(r"mongodb(?:\+srv)?:\/\/[^\s]+:[^\s]+@[^\s]+"),
    "Supabase_JWT": re.compile(
        r"ey[A-Za-z0-9_-]{30,}\.[A-Za-z0-9_-]{30,}\.[A-Za-z0-9_-]{30,}"
    ),
}

_WORKER_ANALYZER = None
_WORKER_RECOGNIZERS = None


def log(*args):
    if DEBUG:
        print(*args)


def _build_presidio_analyzer(model_path, allowed_entities, needs_ner):
    from presidio_analyzer import AnalyzerEngine, RecognizerRegistry

    allowed = set(allowed_entities)
    sorted_allowed = sorted(allowed)

    registry = RecognizerRegistry()
    registry.load_predefined_recognizers(languages=["en"])
    registry.recognizers = [
        r for r in registry.recognizers if set(r.supported_entities) & allowed
    ]

    non_ner_entities = sorted(allowed - NER_ENTITIES)
    non_ner_recognizers = (
        registry.get_recognizers(language="en", entities=non_ner_entities)
        if non_ner_entities
        else []
    )
    non_ner_recognizers = [
        r for r in non_ner_recognizers if not (set(r.supported_entities) & NER_ENTITIES)
    ]

    if not needs_ner:
        return None, non_ner_recognizers

    import spacy
    from presidio_analyzer.nlp_engine import SpacyNlpEngine

    nlp_engine = SpacyNlpEngine(models=[{"lang_code": "en", "model_name": model_path}])
    nlp_engine.nlp = {
        "en": spacy.load(
            model_path,
            exclude=["parser", "tagger", "attribute_ruler", "lemmatizer"],
        )
    }
    analyzer = AnalyzerEngine(
        nlp_engine=nlp_engine,
        registry=registry,
        supported_languages=["en"],
    )
    analyzer.analyze(text="warm up", language="en", entities=sorted_allowed)
    return analyzer, non_ner_recognizers


def _analyze_block_core(analyzer, recognizers, text, entities, threshold):
    entity_set = set(entities)
    if analyzer is not None and (entity_set & NER_ENTITIES):
        raw = analyzer.analyze(
            text=text,
            language="en",
            entities=entities,
            score_threshold=threshold,
        )
        return [
            (r.entity_type, r.start, r.end, r.score)
            for r in raw
            if r.score > threshold and r.entity_type in entity_set
        ]

    out = []
    for rec in recognizers:
        if not (set(rec.supported_entities) & entity_set):
            continue
        try:
            hits = rec.analyze(text, entities, None) or []
        except Exception:
            continue
        for r in hits:
            if r.score > threshold and r.entity_type in entity_set:
                out.append((r.entity_type, r.start, r.end, r.score))
    return out


def _init_worker(model_path, allowed_entities, needs_ner):
    global _WORKER_ANALYZER, _WORKER_RECOGNIZERS
    _WORKER_ANALYZER, _WORKER_RECOGNIZERS = _build_presidio_analyzer(
        model_path, allowed_entities, needs_ner
    )


def _analyze_block_worker(text, entities, threshold):
    return _analyze_block_core(
        _WORKER_ANALYZER, _WORKER_RECOGNIZERS, text, entities, threshold
    )


class PiiWorker(QThread):
    ready = Signal()
    pii_found = Signal(list, str)
    redacted_text = Signal(str)
    nothing_to_redact = Signal()
    history_saved = Signal(int)
    failed = Signal(str)

    def __init__(self):
        super().__init__()
        self._q = queue.Queue()
        self._seq = 0
        self._pending = None
        self._line_cache = OrderedDict()
        self._pool = None
        self._scanning = False
        self._redact_requested = threading.Event()

    def is_scanning(self):
        return self._scanning

    def notify_changed(self):
        self._seq += 1
        self._redact_requested.clear()
        self._q.put(("changed", None))

    def request_redact(self):
        self._redact_requested.set()
        self._q.put(("redact", None))

    def stop(self):
        self._seq += 1
        self._redact_requested.clear()
        self._q.put(("stop", None))

    def _paste(self):
        for _ in range(CLIPBOARD_RETRIES):
            try:
                return self.pyperclip.paste()
            except Exception:
                time.sleep(CLIPBOARD_RETRY_DELAY)
        return None

    def _copy(self, text):
        for _ in range(CLIPBOARD_RETRIES):
            try:
                self.pyperclip.copy(text)
                return True
            except Exception:
                time.sleep(CLIPBOARD_RETRY_DELAY)
        return False

    def _load_engine(self):
        import pyperclip
        from config_store import add_redaction_history_entry, load_settings

        self.pyperclip = pyperclip
        self.add_history = add_redaction_history_entry

        settings = load_settings()
        self.threshold = float(settings.get("confidence_threshold", 0.5))

        allowed = {n for n, on in settings.get("entities", {}).items() if on}

        cred_settings = settings.get("credential_types")
        if cred_settings is None:
            enabled_creds = set(CREDENTIAL_SETTING_TO_ENTITY.values())
        else:
            enabled_creds = {
                CREDENTIAL_SETTING_TO_ENTITY[n]
                for n, on in cred_settings.items()
                if on and n in CREDENTIAL_SETTING_TO_ENTITY
            }

        cred_parts = [
            f"(?P<{api_name.upper()}>{rx.pattern})"
            for api_name, rx in API_PATTERNS.items()
            if api_name.upper() in enabled_creds
        ]
        self._cred_regex = (
            re.compile("|".join(cred_parts), re.DOTALL | re.MULTILINE)
            if cred_parts
            else None
        )

        self.allowed = allowed
        self.presidio_entities = sorted(allowed)
        self.needs_ner = bool(allowed & NER_ENTITIES)

        if self.presidio_entities:
            self.analyzer, self._non_ner_recognizers = _build_presidio_analyzer(
                MODEL_PATH, self.presidio_entities, self.needs_ner
            )
        else:
            self.analyzer = None
            self._non_ner_recognizers = []

    def _get_pool(self):
        if self._pool is None and WORKER_COUNT > 1:
            self._pool = ProcessPoolExecutor(
                max_workers=WORKER_COUNT,
                initializer=_init_worker,
                initargs=(MODEL_PATH, self.presidio_entities, self.needs_ner),
            )
        return self._pool

    def _shutdown_pool(self):
        if self._pool is not None:
            self._pool.shutdown(wait=False, cancel_futures=True)
            self._pool = None

    def _cache_get(self, line):
        val = self._line_cache.get(line)
        if val is not None:
            self._line_cache.move_to_end(line)
        return val

    def _cache_put(self, line, hits):
        self._line_cache[line] = hits
        self._line_cache.move_to_end(line)
        if len(self._line_cache) > CACHE_MAX_LINES:
            self._line_cache.popitem(last=False)

    def _entities_for_line(self, line):
        if len(line) < 3 or not ALNUM_RE.search(line):
            return ()

        ents = set(self.allowed)
        has_digits = bool(FOUR_DIGITS_RE.search(line))
        has_alpha = bool(ALPHA_RE.search(line))

        if "EMAIL_ADDRESS" in ents and "@" not in line:
            ents.discard("EMAIL_ADDRESS")
        if "URL" in ents and "." not in line:
            ents.discard("URL")
        if not has_digits:
            ents -= DIGIT_ENTITIES
        if not has_alpha:
            ents -= {
                "PERSON",
                "LOCATION",
                "ORGANIZATION",
                "NRP",
                "EMAIL_ADDRESS",
                "URL",
            }
            if not has_digits:
                ents.discard("DATE_TIME")

        return tuple(sorted(ents))

    def _pack_blocks(self, uncached_lines):
        buckets = {}
        empty_lines = []
        for line in uncached_lines:
            ents = self._entities_for_line(line)
            if not ents:
                empty_lines.append(line)
            else:
                buckets.setdefault(ents, []).append(line)

        blocks = []
        sep_len = len(BLOCK_SEP)
        for ents, bucket_lines in buckets.items():
            ent_list = list(ents)
            block_lines = []
            starts = []
            ends = []
            pos = 0
            for line in bucket_lines:
                line_len = len(line)
                if block_lines and pos + line_len > BLOCK_MAX_CHARS:
                    blocks.append(
                        (
                            BLOCK_SEP.join(block_lines),
                            block_lines,
                            starts,
                            ends,
                            ent_list,
                        )
                    )
                    block_lines, starts, ends, pos = [], [], [], 0
                starts.append(pos)
                ends.append(pos + line_len)
                block_lines.append(line)
                pos += line_len + sep_len
            if block_lines:
                blocks.append(
                    (
                        BLOCK_SEP.join(block_lines),
                        block_lines,
                        starts,
                        ends,
                        ent_list,
                    )
                )

        return blocks, empty_lines

    def _unpack_block_hits(self, raw_hits, block_lines, starts, ends):
        per_line = {line: [] for line in block_lines}
        for entity_type, start, end, score in raw_hits:
            if end <= start:
                continue
            idx = bisect.bisect_right(starts, start) - 1
            if idx < 0:
                continue
            if start >= starts[idx] and end <= ends[idx]:
                line = block_lines[idx]
                local_start = start - starts[idx]
                local_end = end - starts[idx]
                per_line[line].append((entity_type, local_start, local_end, score))
        return per_line

    def _collect_findings(self, lines, line_hits, seen, found, results):
        added = False
        for line_no, offset, line in lines:
            hits = line_hits.get(line)
            if not hits:
                continue
            for entity_type, start, end, score in hits:
                key = (line_no, start, end, entity_type)
                if key in seen:
                    continue
                seen.add(key)
                added = True
                found.append(
                    {
                        "line": line_no,
                        "entity_type": entity_type,
                        "confidence": int(score * 100),
                        "text": line[start:end],
                    }
                )
                results.append((offset + start, offset + end, entity_type, score))
                log(f"Found: Line {line_no}: {entity_type} ({int(score * 100)}%)")
        return added

    def _publish(self, text, found, results):
        self._pending = (
            text,
            list(results),
            sorted({f["line"] for f in found}),
        )
        if not self._redact_requested.is_set():
            self.pii_found.emit(list(found), text)

    def _scan(self, text, seq):
        self._pending = None
        self._scanning = True
        try:
            lines, pos = [], 0
            for i, chunk in enumerate(text.splitlines(keepends=True), start=1):
                line = chunk.splitlines()[0]
                if line.strip():
                    lines.append((i, pos, line))
                pos += len(chunk)
            if not lines:
                return []

            n_lines = len(lines)
            tail_start = max(PRIORITY_EDGE_LINES, n_lines - PRIORITY_EDGE_LINES)
            prioritized = (
                lines[:PRIORITY_EDGE_LINES]
                + lines[tail_start:]
                + lines[PRIORITY_EDGE_LINES:tail_start]
            )
            unique = list(dict.fromkeys(line for _, _, line in prioritized))

            found, results, seen = [], [], set()
            emitted_any = False

            if self._cred_regex:
                cred_by_line = {}
                for line in unique:
                    matches = [
                        (m.lastgroup, m.start(), m.end(), 1.0)
                        for m in self._cred_regex.finditer(line)
                    ]
                    if matches:
                        cred_by_line[line] = matches
                if self._collect_findings(lines, cred_by_line, seen, found, results):
                    self._publish(text, found, results)
                    emitted_any = True

            if not self.presidio_entities:
                return found

            cached_hits = {}
            uncached = []
            for line in unique:
                hit = self._cache_get(line)
                if hit is not None:
                    if hit:
                        cached_hits[line] = hit
                else:
                    uncached.append(line)

            if cached_hits and self._collect_findings(
                lines, cached_hits, seen, found, results
            ):
                if not emitted_any or not uncached:
                    self._publish(text, found, results)
                    emitted_any = True

            if not uncached:
                if found and not emitted_any:
                    self._publish(text, found, results)
                return found

            blocks, empty_lines = self._pack_blocks(uncached)
            for line in empty_lines:
                self._cache_put(line, [])

            if not blocks:
                if found:
                    self._publish(text, found, results)
                return found

            line_to_entries = {}
            for entry in lines:
                line_to_entries.setdefault(entry[2], []).append(entry)

            stage2_added = False
            use_pool = len(blocks) >= PARALLEL_MIN_BLOCKS and WORKER_COUNT > 1

            if use_pool:
                pool = self._get_pool()
                future_map = {
                    pool.submit(
                        _analyze_block_worker, b_text, b_ents, self.threshold
                    ): (b_lines, b_starts, b_ends)
                    for b_text, b_lines, b_starts, b_ends, b_ents in blocks
                }
                for fut in as_completed(future_map):
                    if self._seq != seq:
                        for f in future_map:
                            f.cancel()
                        return None
                    b_lines, b_starts, b_ends = future_map[fut]
                    raw_hits = fut.result()
                    per_line = self._unpack_block_hits(
                        raw_hits, b_lines, b_starts, b_ends
                    )
                    block_entries = []
                    for line, hits in per_line.items():
                        self._cache_put(line, hits)
                        if hits:
                            block_entries.extend(line_to_entries[line])
                    if block_entries and self._collect_findings(
                        block_entries, per_line, seen, found, results
                    ):
                        stage2_added = True
                        if not emitted_any:
                            self._publish(text, found, results)
                            emitted_any = True
            else:
                for b_text, b_lines, b_starts, b_ends, b_ents in blocks:
                    if self._seq != seq:
                        return None
                    raw_hits = _analyze_block_core(
                        self.analyzer,
                        self._non_ner_recognizers,
                        b_text,
                        b_ents,
                        self.threshold,
                    )
                    per_line = self._unpack_block_hits(
                        raw_hits, b_lines, b_starts, b_ends
                    )
                    block_entries = []
                    for line, hits in per_line.items():
                        self._cache_put(line, hits)
                        if hits:
                            block_entries.extend(line_to_entries[line])
                    if block_entries and self._collect_findings(
                        block_entries, per_line, seen, found, results
                    ):
                        stage2_added = True

            if stage2_added or (found and not emitted_any):
                found.sort(key=lambda f: (f["line"], f["entity_type"]))
                self._publish(text, found, results)

            return found
        finally:
            self._scanning = False

    def _redact(self, text):
        if not self._pending or self._pending[0] != text:
            return None
        _, results, lines = self._pending

        ordered = sorted(results, key=lambda r: (r[0], -r[3], -(r[1] - r[0])))

        parts = []
        cursor = 0
        for start, end, entity_type, _ in ordered:
            if start < cursor:
                continue
            parts.append(text[cursor:start])
            parts.append(f"<{entity_type}>")
            cursor = end
        parts.append(text[cursor:])

        return "".join(parts), lines

    def run(self):
        try:
            self._load_engine()
        except Exception as e:
            self.failed.emit(str(e))
            return

        print("Monitoring clipboard for changes... Press Ctrl+C to stop.")
        self.ready.emit()

        last_text = self._paste() or ""

        try:
            while True:
                items = [self._q.get()]
                while True:
                    try:
                        items.append(self._q.get_nowait())
                    except queue.Empty:
                        break

                for idx, (kind, _) in enumerate(items):
                    if kind == "stop":
                        return

                    if kind == "changed":
                        if any(k == "changed" for k, _ in items[idx + 1 :]):
                            continue
                        seq = self._seq
                        text = self._paste()
                        if text is None or text == last_text:
                            continue
                        last_text = text
                        self._pending = None
                        log("\n--- Clipboard Changed: Starting PII Scan ---\n")
                        try:
                            found = self._scan(text, seq)
                        except Exception as e:
                            print(f"Scan failed: {e}")
                            continue
                        if found is None:
                            log("Scan aborted: clipboard changed again.")
                            continue
                        log("\n--- Scan Complete ---\n")

                    elif kind == "redact":
                        self._redact_requested.clear()
                        try:
                            res = self._redact(last_text)
                        except Exception as e:
                            print(f"Redaction failed: {e}")
                            res = None
                        if res is None:
                            self.nothing_to_redact.emit()
                            continue
                        out, lines = res
                        original = last_text
                        last_text = out
                        self._pending = None
                        if not self._copy(out):
                            print("Could not write to the clipboard.")
                            self.nothing_to_redact.emit()
                            continue
                        self.redacted_text.emit(out)
                        try:
                            hid = self.add_history(
                                original_text=original,
                                redacted_text=out,
                                line_numbers=lines,
                            )
                            self.history_saved.emit(hid or 0)
                        except Exception as e:
                            print(f"Failed to save redaction history: {e}")
        finally:
            self._shutdown_pool()


def main():
    print("Loading PrePaste...")
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    worker = PiiWorker()

    bar = NotificationBar.starting(menu_items=DEFAULT_MENU_ITEMS)
    bar.show_animated()

    def on_redact_clicked():
        if worker.is_scanning():
            bar.present(
                status="ready",
                title="Finishing scan...",
                message="Redacting clipboard automatically.",
                secondary_text="Dismiss",
                duration=5000,
            )
        worker.request_redact()

    bar.primary_clicked.connect(on_redact_clicked)
    bar.secondary_clicked.connect(lambda: print("secondary"))
    bar.option_selected.connect(lambda t: print("selected:", t))
    bar.disable_requested.connect(lambda m: print(f"disable notifications for {m} min"))
    bar.settings_requested.connect(lambda: print("open settings"))

    app.clipboard().dataChanged.connect(worker.notify_changed)

    def on_ready():
        bar.present(
            status="ready",
            title="PrePaste is ready",
            message="Clipboard protection is active.",
            secondary_text="Dismiss",
            duration=10000,
        )

    def on_pii(entities, _text):
        kinds = ", ".join(sorted({e["entity_type"] for e in entities}))
        options = [
            f"Line {e['line']}: {e['entity_type']} ({e['confidence']}%)"
            for e in entities[:MAX_UI_OPTIONS]
        ]
        if len(entities) > MAX_UI_OPTIONS:
            options.append(f"... and {len(entities) - MAX_UI_OPTIONS} more")
        bar.present(
            status="warning",
            title="Sensitive data detected",
            message=f"{len(entities)} item(s): {kinds}",
            primary_text="Redact",
            secondary_text="Dismiss",
            options=options,
            expand_label="{count} findings",
            duration=10000,
        )

    def on_redacted(_out):
        bar.present(
            status="valid",
            title="Clipboard redacted",
            message="Sensitive data was replaced.",
            secondary_text="Dismiss",
            duration=5000,
        )

    def on_nothing():
        bar.present(
            status="warning",
            title="Nothing to redact",
            message="The clipboard changed or could not be updated.",
            secondary_text="Dismiss",
            duration=5000,
        )

    def on_failed(msg):
        print(f"Failed to start PrePaste: {msg}")
        bar.present(
            status="warning",
            title="PrePaste failed to start",
            message=msg[:120],
            secondary_text="Dismiss",
            duration=10000,
        )

    worker.ready.connect(on_ready)
    worker.pii_found.connect(on_pii)
    worker.redacted_text.connect(on_redacted)
    worker.nothing_to_redact.connect(on_nothing)
    worker.failed.connect(on_failed)

    py_signal.signal(py_signal.SIGINT, lambda *_: app.quit())
    tick = QTimer()
    tick.start(200)
    tick.timeout.connect(lambda: None)

    app.aboutToQuit.connect(lambda: (worker.stop(), worker.wait(2000)))

    worker.start()
    sys.exit(app.exec())


if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()
