from fastapi import Request


def get_store(request: Request):
    return getattr(request.state, "store", request.app.state.store)


def get_provider(request: Request):
    return request.app.state.provider