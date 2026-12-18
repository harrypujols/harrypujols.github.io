# Super Default Boilerplate
#
# All tooling is a local Python 3 script (tools/ssg.py) that uses only the
# Python standard library: nothing is downloaded or installed.
#
#   make build    clean ./public and build the site (development)
#   make deploy   production build into ./docs (PREFIX=/repo/ for a sub-path)
#   make start    build, serve on http://localhost:8080 and live-reload on change
#   make clean    delete ./public
#   make scripts  update the imports in dev/js/scripts.js (even with auto off)
#   make test     run the tooling's unit tests

ifeq ($(OS),Windows_NT)
  PYTHON ?= python
else
  PYTHON ?= python3
endif

SSG    := $(PYTHON) tools/ssg.py
PORT   ?=
PREFIX ?=

.DEFAULT_GOAL := help
.PHONY: help build deploy start serve clean scripts test check

help: ## Show this help
	@$(PYTHON) -c "import re;[print('  make %-8s %s' % m.groups()) for m in (re.match(r'^([a-z]+):.*?## (.*)$$', l) for l in open('Makefile')) if m]"

build: ## Clean ./public and build the site (development)
	@$(SSG) build

deploy: ## Production build into ./docs (PREFIX=/repo/ for a sub-path)
	@$(SSG) deploy $(if $(PREFIX),--path-prefix $(PREFIX),)

start: ## Build, serve with live reload, rebuild on change (PORT=8080)
	@$(SSG) serve $(if $(PORT),--port $(PORT),)

serve: start

clean: ## Delete ./public
	@$(SSG) clean

scripts: ## Update the imports in dev/js/scripts.js (even when scripts.auto is off)
	@$(SSG) scripts

test: ## Run the tooling's unit tests
	@$(PYTHON) -m unittest discover -s tools/tests -t tools

check: ## Check that a suitable Python is available
	@$(PYTHON) -c "import sys; assert sys.version_info >= (3, 8), 'Python 3.8+ required'; print('Python', sys.version.split()[0], 'OK')"
