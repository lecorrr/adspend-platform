"""The adspend app: the agency's clients, their ad accounts and monthly budgets, the pacing the
daily job sends, and the alerts it raises. Django on Postgres.

It depends on the pipeline's core for the rules of accounts, budgets and pacing, and on nothing
else of the pipeline; the pipeline knows the app only by its HTTP API.
"""
