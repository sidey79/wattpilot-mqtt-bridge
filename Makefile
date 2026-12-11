.PHONY: test test-docker verify image compose

test:
	PYTHONPATH=src python3 -m unittest discover -s tests -t . -v

verify:
	python3 -m compileall -q src tests
	PYTHONPATH=src python3 -m unittest discover -s tests -t .
	docker compose config --quiet
	docker compose -f docker-compose.yml -f docker-compose.mqtt.yml config --quiet
	docker compose -f docker-compose.yml -f docker-compose.secret.yml config --quiet

image:
	docker build -t wattpilot-mqtt-bridge .

compose:
	docker compose up --build

# Same tests inside the built image (for hosts without Python 3.13).
test-docker: image
	docker run --rm -v $(CURDIR):/w -w /w -e PYTHONPATH=/deps:/w/src --entrypoint python3 wattpilot-mqtt-bridge -m unittest discover -s tests -t .
