import secrets
from urllib.parse import urlparse

from fastapi import Request
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from ..common import MAX_UPLOAD_BYTES
from .policy import Role, resolve_role

# Role → numeric rank for comparison in middleware.
RANK = {role.name.lower(): int(role) for role in Role}


def install_security(application, settings):
    # 1. Add standard FastAPI CORS Middleware to allow Next.js (port 3000)
    application.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:3000", "http://127.0.0.1:3000"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    application.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "[::1]", "testserver"])

    @application.middleware("http")
    async def local_safety(request: Request, call_next):
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            origin = request.headers.get("origin")

            # 2. Whitelist the Next.js frontend to bypass the strict local_safety block
            is_allowed_frontend = origin in ["http://localhost:3000", "http://127.0.0.1:3000"]

            if not is_allowed_frontend:
                if request.headers.get("sec-fetch-site") == "cross-site" or (origin and urlparse(origin).netloc != request.headers.get("host")):
                    return JSONResponse({"detail": "Cross-origin writes are disabled"}, status_code=403)

        protected = request.url.path.startswith("/api/") and request.url.path != "/api/capabilities"
        tenancy = getattr(application.state, "tenancy", None)
        if tenancy is not None and protected:
            scheme, _, token = request.headers.get("authorization", "").partition(" ")
            principal = tenancy.identities.authenticate(token) if scheme.lower() == "bearer" else None
            if principal is None:
                return JSONResponse({"detail": "A valid tenant access key is required"}, status_code=401,
                                    headers={"WWW-Authenticate": "Bearer", "Cache-Control": "no-store"})
            if not tenancy.identities.consume_request(principal.tenant):
                return JSONResponse({"detail": "Tenant request budget exceeded"}, status_code=429, headers={"Retry-After": "60"})
            required = resolve_role(request)
            if required is None or required == Role.DENY or RANK[principal.role] < int(required):
                return JSONResponse({"detail": "Your role cannot perform this operation"}, status_code=403)
            request.state.actor, request.state.role = principal.name, principal.role
            request.state.tenant = principal.tenant
            request.state.store, request.state.worker = tenancy.runtime(principal.tenant)
        elif settings.principals and protected:
            scheme, _, token = request.headers.get("authorization", "").partition(" ")
            principal = None
            if scheme.lower() == "bearer" and token:
                for configured in settings.principals:
                    if secrets.compare_digest(configured.token.encode(), token.encode()):
                        principal = configured
            if principal is None:
                return JSONResponse({"detail": "A valid bearer token is required"}, status_code=401,
                                    headers={"WWW-Authenticate": "Bearer"})
            required = resolve_role(request)
            if required is None or required == Role.DENY or RANK[principal.role] < int(required):
                return JSONResponse({"detail": "Your role cannot perform this operation"}, status_code=403)
            request.state.actor = principal.name
            request.state.role = principal.role
        else:
            request.state.actor = None
            request.state.role = "admin"

        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            chunks = bytearray()
            async for chunk in request.stream():
                if len(chunks) + len(chunk) > MAX_UPLOAD_BYTES:
                    return JSONResponse({"detail": "Request exceeds 4 MiB limit"}, status_code=413)
                chunks.extend(chunk)
            request._body = bytes(chunks)

        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"

        # 3. Loosen Referrer-Policy slightly so the API accepts calls from your separate frontend
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Cache-Control"] = "no-store" if protected else "no-cache"

        if request.url.path in {"/", "/analyst", "/catalog"}:
            response.headers["Content-Security-Policy"] = "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' blob: data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        return response
