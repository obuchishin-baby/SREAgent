from hashlib import blake2b
from math import sqrt

from .bm25 import tokenize


MODEL = "local-word-trigram-hash-v1"
DIMENSION = 512


class LocalEmbedding:
    """Project word and character features into a fixed, normalized local vector."""

    def embed(self, texts):
        vectors = []
        for content in texts:
            vector = [0.] * DIMENSION
            for token in sorted(set(tokenize(content))):
                padded = f"^{token}$"
                features = [(f"w:{token}", 2.)]
                features.extend((f"g:{padded[i:i+3]}", 1.) for i in range(len(padded) - 2))
                for feature, weight in features:
                    code = blake2b(feature.encode(), digest_size=8).digest()
                    bucket = int.from_bytes(code[:4], "little") % DIMENSION
                    vector[bucket] += weight if code[4] & 1 else -weight
            norm = sqrt(sum(value * value for value in vector))
            vectors.append(tuple(value / norm for value in vector) if norm else tuple(vector))
        return vectors
