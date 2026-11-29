#!/usr/bin/env bash
docker rm -f xandpedia >/dev/null 2>&1 && echo "XandPedia stopped." || echo "XandPedia was not running."
