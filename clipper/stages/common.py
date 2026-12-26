"""Exceptions every step uses."""


class Cancelled(Exception): pass
class OllamaError(RuntimeError): pass  # a real model error (out of memory, bad request) is not worth retrying
