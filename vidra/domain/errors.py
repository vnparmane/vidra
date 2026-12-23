class Conflict(ValueError):
    pass


class NotFound(KeyError):
    pass


class ProviderUnavailable(RuntimeError):
    pass


class IntegrityFailure(RuntimeError):
    pass


class BackendUnavailable(RuntimeError):
    pass