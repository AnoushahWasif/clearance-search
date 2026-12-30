import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from clearance_search import model
from clearance_search.model import Embedder, ModelFileError


def closest(embedder: Embedder, question: str, passages: list[str]) -> str:
    scores = np.array(embedder.passages(passages)) @ np.array(embedder.question(question))
    return passages[int(scores.argmax())]


@pytest.mark.parametrize(
    ("question", "answer"),
    [
        ("How much holiday do I get?", "Full-time staff receive 25 days of paid annual leave."),
        ("My laptop was stolen, who do I tell?", "Report lost or missing equipment to IT security within one hour."),
        ("Can I work from another country?", "Remote work abroad needs written approval from your manager."),
    ],
)
def test_finds_a_rewording(embedder: Embedder, question: str, answer: str) -> None:
    passages = [
        "Full-time staff receive 25 days of paid annual leave.",
        "Report lost or missing equipment to IT security within one hour.",
        "Remote work abroad needs written approval from your manager.",
        "The canteen is open from eight until three.",
        "Invoices are paid thirty days after they arrive.",
    ]
    assert closest(embedder, question, passages) == answer


def test_vectors_fit_the_table_and_have_length_one(embedder: Embedder) -> None:
    vectors = np.array(embedder.passages(["leave", "", "\U0001f600", "x" * 5000, "word " * 3000]))
    assert vectors.shape == (5, 384)
    assert np.allclose(np.linalg.norm(vectors, axis=1), 1)


def test_batches_dont_change_the_result(embedder: Embedder) -> None:
    texts = [f"Rule {n}. " + "Ask your manager first. " * (n % 7) for n in range(model.BATCH + 3)]
    alone = [embedder.passages([text])[0] for text in texts]
    assert np.allclose(embedder.passages(texts), alone, atol=1e-4)
    assert embedder.passages([]) == []


def test_question_and_passage_are_embedded_differently(embedder: Embedder) -> None:
    assert not np.allclose(embedder.question("annual leave"), embedder.passages(["annual leave"])[0], atol=1e-3)


def test_changed_or_missing_file_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ModelFileError, match="missing"):
        Embedder(tmp_path)
    (tmp_path / model.VOCABULARY).write_text("{}")
    with pytest.raises(ModelFileError, match="tested with"):
        Embedder(tmp_path)


def test_download_checks_what_it_got(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def tampered(repo: str, name: str, *, revision: str, local_dir: Path) -> None:
        (local_dir / name).parent.mkdir(parents=True, exist_ok=True)
        (local_dir / name).write_bytes(b"something else")

    monkeypatch.setattr(model, "hf_hub_download", tampered)
    monkeypatch.setenv("MODEL_DIR", str(tmp_path))
    with pytest.raises(SystemExit, match="tested with"):
        model.main()


def test_command_accepts_a_good_copy(embedder: Embedder) -> None:
    done = subprocess.run([sys.executable, "-m", "clearance_search.model"], capture_output=True, text=True, timeout=120)
    assert (done.returncode, "model ready" in done.stdout) == (0, True), done.stderr
