def register(hooks):
    def add(payload, content=None, **_):
        words = len((payload.get("content") or "").split())
        payload["reading_time"] = max(1, round(words / 220))
        return payload
    hooks.add_filter("public_post_payload", add)
