"""Short-lived, branch-scoped results from the first face-recognition scan."""

import secrets
import time


class PendingRecognitionStore:
    def __init__(self, ttl_seconds=300, clock=None):
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive")
        self._ttl_seconds = ttl_seconds
        self._clock = clock or time.monotonic
        self._recognitions = {}
        self._branch_tokens = {}

    def create(self, branch_id, recognition):
        self._remove_expired()
        self.discard_branch(branch_id)
        token = secrets.token_urlsafe(32)
        self._recognitions[token] = (
            branch_id,
            self._clock() + self._ttl_seconds,
            recognition,
        )
        self._branch_tokens[branch_id] = token
        return token

    def get(self, branch_id, token):
        self._remove_expired()
        entry = self._recognitions.get(token)
        if entry is None:
            raise ValueError("Kết quả nhận diện đã hết hạn hoặc đã được sử dụng; hãy quét lại.")
        owner_branch_id, _, recognition = entry
        if owner_branch_id != branch_id:
            raise ValueError("Kết quả nhận diện không thuộc chi nhánh này.")
        return dict(recognition)

    def consume(self, branch_id, token):
        recognition = self.get(branch_id, token)
        self._discard_token(token)
        return recognition

    def discard_branch(self, branch_id):
        token = self._branch_tokens.get(branch_id)
        if token is not None:
            self._discard_token(token)

    def _remove_expired(self):
        now = self._clock()
        for token, (_, expires_at, _) in list(self._recognitions.items()):
            if expires_at <= now:
                self._discard_token(token)

    def _discard_token(self, token):
        entry = self._recognitions.pop(token, None)
        if entry is None:
            return
        branch_id = entry[0]
        if self._branch_tokens.get(branch_id) == token:
            del self._branch_tokens[branch_id]
