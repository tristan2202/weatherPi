#!/usr/bin/env python3
import xmlrpc.client
import time

print("Starting single-call test...")
time.sleep(5)  # give you time to watch journalctl

s = xmlrpc.client.ServerProxy("http://127.0.0.1:7362")

print("Trying modem.get_name()...")
print("Modem:", s.modem.get_name())

print("Trying small text fetch...")
print("Text (100 chars):", repr(s.text.get_rx(100)))

print("Test finished – no more calls")
