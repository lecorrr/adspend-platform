"""Password hashing: Argon2id at OWASP's minimum cost.

Django's own Argon2 parameters take 100 MiB per hash; a few sign-ins at once would not fit a small
Cloud Run instance. OWASP's minimum, 19 MiB with two passes on one lane, is still well beyond what
makes guessing cheap.
"""

from django.contrib.auth.hashers import Argon2PasswordHasher


class Argon2idHasher(Argon2PasswordHasher):
    algorithm = "argon2"
    memory_cost = 19 * 1024  # KiB
    time_cost = 2
    parallelism = 1
