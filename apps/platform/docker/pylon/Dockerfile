# syntax=docker/dockerfile:1

# Digest-pinned Pylon 2.3.3 with TurboBT's WebSocket frame ceiling raised from
# websockets' 1 MiB default to 16 MiB. Subtensor spec_version 600 metadata is
# 1,060,218 bytes (> 1,048,576), which otherwise triggers HTTP 1009 close loops
# and stalls Pylon's recent-neurons cache.
FROM docker.io/backenddevelopersltd/bittensor-pylon:2.3.3@sha256:162a2c56b1183b1420d1c86dad135334380aeadb78e609ded4f52fd6d169efc5

RUN /app/pylon_service/.venv/bin/python - <<'PY'
import hashlib, pathlib
p = pathlib.Path("/app/pylon_service/.venv/lib/python3.13/site-packages/turbobt/substrate/transports/websocket.py")
src = p.read_text()
expected = "142598740ace831710fe18e3d50c82e7e38c6d5673dc47b3c127dccab03990ce"
actual = hashlib.sha256(src.encode()).hexdigest()
assert actual == expected, f"unexpected websocket.py hash: {actual}"
old = """        self.__connections = self._connections_generator(
            websockets.asyncio.client.connect(
                uri,
                open_timeout=timeout.connect,
                **kwargs,
            ),
        )
"""
new = """        kwargs.setdefault("max_size", 16 * 1024 * 1024)
        self.__connections = self._connections_generator(
            websockets.asyncio.client.connect(
                uri,
                open_timeout=timeout.connect,
                **kwargs,
            ),
        )
"""
assert src.count(old) == 1, "websocket.py anchor mismatch"
patched = src.replace(old, new, 1)
compile(patched, str(p), "exec")
p.write_text(patched)
PY
