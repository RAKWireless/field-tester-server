.PHONY:

init:
	test -d .env || virtualenv .env
	. .env/bin/activate ; pip install -Ur requirements.txt

run:
	set -e ; . .env/bin/activate ; python3 server.py

test:
	set -e ; . .env/bin/activate ; python3 -m unittest discover -s ../tests -v

clean:
	rm -rf .env
	find -iname "*.pyc" -delete
	find -iname "__pycache__" -delete

