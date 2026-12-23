import logging

from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from ..domain.errors import BackendUnavailable, Conflict, IntegrityFailure, NotFound, ProviderUnavailable


logger = logging.getLogger("earthwatch.api")


def install_errors(application):
    @application.exception_handler(BackendUnavailable)
    async def backend_failure(request, exception):
        return JSONResponse({"detail": "Configured catalog backend unavailable; no local fallback was used"}, status_code=503)

    @application.exception_handler(RequestValidationError)
    async def invalid_input(request, exception):
        return JSONResponse({"detail": [{"loc": item["loc"], "msg": item["msg"], "type": item["type"]}
                                        for item in exception.errors()]}, status_code=422)

    @application.exception_handler(Conflict)
    async def conflict(request, exception):
        return JSONResponse({"detail": str(exception)}, status_code=409)

    @application.exception_handler(ValueError)
    async def value_error(request, exception):
        message = str(exception)
        status = 413 if "4 MiB" in message else 422
        return JSONResponse({"detail": message}, status_code=status)

    @application.exception_handler(NotFound)
    async def missing(request, exception):
        return JSONResponse({"detail": str(exception.args[0])}, status_code=404)

    @application.exception_handler(ProviderUnavailable)
    async def provider_failure(request, exception):
        logger.warning("Provider unavailable: %s", exception.__cause__)
        return JSONResponse({"detail": str(exception)}, status_code=502)

    @application.exception_handler(IntegrityFailure)
    async def storage_failure(request, exception):
        logger.error("Storage integrity failure: %s", exception)
        return JSONResponse({"detail": "Stored imagery failed integrity checks; inspect the integrity report"}, status_code=503)