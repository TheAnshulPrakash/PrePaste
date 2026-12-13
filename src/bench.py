import os
import time
import pyperclip
import spacy
from presidio_analyzer import RecognizerRegistry
from presidio_analyzer.nlp_engine import SpacyNlpEngine
from config_store import load_settings

MODEL_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "en_core_web_sm-3.8.0"
)

t0 = time.perf_counter()
text = pyperclip.paste()
print(
    f"paste: {(time.perf_counter() - t0)*1000:.1f} ms | chars: {len(text)} | lines: {len(text.splitlines())}"
)

settings = load_settings()
allowed = {n for n, on in settings.get("entities", {}).items() if on}
print(f"enabled entities: {sorted(allowed)}")

registry = RecognizerRegistry()
registry.load_predefined_recognizers(languages=["en"])
recognizers = [r for r in registry.recognizers if set(r.supported_entities) & allowed]

t0 = time.perf_counter()
nlp = spacy.load(
    MODEL_PATH, exclude=["parser", "tagger", "attribute_ruler", "lemmatizer"]
)
nlp.max_length = max(nlp.max_length, len(text) + 100)
nlp_engine = SpacyNlpEngine(models=[{"lang_code": "en", "model_name": MODEL_PATH}])
nlp_engine.nlp = {"en": nlp}
print(f"model load: {(time.perf_counter() - t0)*1000:.1f} ms")

t0 = time.perf_counter()
artifacts = nlp_engine.process_text(text, language="en")
print(f"spacy + NlpArtifacts: {(time.perf_counter() - t0)*1000:.1f} ms")

timings = []
for rec in recognizers:
    ents = sorted(set(rec.supported_entities) & allowed)
    t0 = time.perf_counter()
    hits = rec.analyze(text, ents, artifacts) or []
    dt = (time.perf_counter() - t0) * 1000
    timings.append((dt, rec.name, len(hits)))

for dt, name, count in sorted(timings, reverse=True):
    print(f"  {dt:8.1f} ms | {name} ({count} hits)")

t0 = time.perf_counter()
pyperclip.copy(text)
print(f"copy: {(time.perf_counter() - t0)*1000:.1f} ms")
