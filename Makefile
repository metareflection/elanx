.PHONY: precommit
precommit: precommit-hook tests
	uv build --quiet

.PHONY: precommit-hook
precommit-hook:
	@! git rev-parse --git-dir >/dev/null 2>&1 || \
	test -n "$$(git config --get core.hooksPath)" || \
	test -e "$$(git rev-parse --git-path hooks/pre-push)" || \
	test -L "$$(git rev-parse --git-path hooks/pre-push)" || ( \
		cd "$$(git rev-parse --path-format=absolute --git-common-dir)" && mkdir -p hooks && \
		printf '#!/bin/sh\nmake precommit\n' > hooks/pre-push && chmod +x hooks/pre-push \
	)

.PHONY: tests
tests:
	uv run --locked python -m unittest discover -s tests
