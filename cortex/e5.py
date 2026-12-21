"""CPU-only, offline inference for a pinned multilingual E5 Small export."""

import hashlib
from pathlib import Path

FILES = {
    "model.onnx": "ca456c06b3a9505ddfd9131408916dd79290368331e7d76bb621f1cba6bc8665",
    "tokenizer.json": "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39",
}


def _verified(folder: Path, name: str, size: int) -> bytes:
    with (folder / name).open("rb") as stream:
        data = stream.read(size + 1)
    if len(data) != size or hashlib.sha256(data).hexdigest() != FILES[name]:
        raise ValueError("unexpected E5 model file")
    return data


class MultilingualE5:
    def __init__(self, folder: Path):
        import onnxruntime as ort
        from tokenizers import Tokenizer

        self.tokenizer = Tokenizer.from_buffer(_verified(folder, "tokenizer.json", 17_082_730))
        self.tokenizer.no_padding()
        self.tokenizer.no_truncation()
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        self.session = ort.InferenceSession(
            _verified(folder, "model.onnx", 470_268_510),
            sess_options=options,
            providers=["CPUExecutionProvider"],
        )

    def encode(self, texts: list[str], *, query: bool = False):
        """Include the task prefix on every window, including long-message tails."""
        import numpy as np

        prefix = self.tokenizer.encode(
            "query:" if query else "passage:", add_special_tokens=False
        ).ids
        start, end = self.tokenizer.token_to_id("<s>"), self.tokenizer.token_to_id("</s>")
        width = 512 - len(prefix) - 2
        rows = np.zeros((len(texts), 384), dtype=np.float32)
        windows = []
        for index, text in enumerate(texts):
            ids = self.tokenizer.encode(text, add_special_tokens=False).ids
            for offset in range(0, max(1, len(ids)), width):
                windows.append((index, [start, *prefix, *ids[offset : offset + width], end]))

        # Mask padding out of the average. Summing before L2 normalization
        # weights each window by its token count, even a short last window.
        for offset in range(0, len(windows), 8):
            batch = windows[offset : offset + 8]
            ids = np.full(
                (len(batch), max(len(tokens) for _, tokens in batch)),
                self.tokenizer.token_to_id("<pad>"),
                dtype=np.int64,
            )
            mask = np.zeros_like(ids)
            for n, (_, tokens) in enumerate(batch):
                ids[n, : len(tokens)] = tokens
                mask[n, : len(tokens)] = 1
            inputs = {
                "input_ids": ids,
                "attention_mask": mask,
                "token_type_ids": np.zeros_like(ids),
            }
            hidden = self.session.run(
                None, {i.name: inputs[i.name] for i in self.session.get_inputs()}
            )[0]
            for n, (index, tokens) in enumerate(batch):
                rows[index] += hidden[n, : len(tokens)].sum(axis=0)
        norms = np.linalg.norm(rows, axis=1, keepdims=True)
        if not np.isfinite(norms).all() or (norms <= 0).any():
            raise ValueError("invalid E5 output")
        return rows / norms
