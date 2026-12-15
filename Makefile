.PHONY: precommit
precommit:
	uv run --locked python -m unittest discover -s tests
	uv build --quiet
