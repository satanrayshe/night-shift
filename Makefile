# Optional wrapper. Everything here is a plain `nightshift` command; make is not required.
.PHONY: up down test break trap eval
up:
	nightshift up
down:
	nightshift down
test:
	python -m pytest -q
break:
	nightshift break FAULT=$(FAULT) SEED=$(SEED)
trap:
	nightshift trap PACK=$(PACK)
eval:
	nightshift eval
