# GNU Make 3.81. Keep orchestration in the portable Python entry point.
targets = check check-docs check-core check-contracts check-integration check-replay check-all doctor install-tools bootstrap format run-core
targets += check-boundaries bootstrap-macos check-macos bootstrap-android check-android
targets += check-risks probe-macos-window
targets += build-macos build-verification check-m1 check-m2 check-m3a check-m3b check-m3c check-m3d check-m5 check-handoff probe-ci-fault
targets += check-android-app build-android install-android smoke-android
.PHONY: $(targets)
$(targets):
	@python3 -IB scripts/dev.py $@

.PHONY: verify-baseline
verify-baseline:
	@python3 -IB scripts/verify_baseline.py

.PHONY: run-android-zeroemu
run-android-zeroemu:
	@python3 -IB scripts/zeroemu_android.py

.PHONY: pair-m5b probe-m5b pair-m5c probe-m5c probe-m5d-readiness probe-m5d-notification-state probe-m5d-alarm-delivery
pair-m5c: build/m5b/Pairing.app/Contents/MacOS/HestiaPairing
	@.venv/bin/python -IB -m hestia_core.lan_main --m5c $(M5_INTERFACE)

probe-m5c: build/m5b/Pairing.app/Contents/MacOS/HestiaPairing
	@python3 -IB scripts/android.py probe-m5c

probe-m5d-readiness:
	@python3 -IB scripts/android.py probe-m5d-readiness

probe-m5d-notification-state:
	@python3 -IB scripts/android.py probe-m5d-notification-state

probe-m5d-alarm-delivery:
	@python3 -IB scripts/android.py probe-m5d-alarm-delivery

probe-m5b: build/m5b/Pairing.app/Contents/MacOS/HestiaPairing
	@python3 -IB scripts/android.py probe-m5b

pair-m5b: build/m5b/Pairing.app/Contents/MacOS/HestiaPairing
	@.venv/bin/python -IB -m hestia_core.lan_main $(M5_INTERFACE)

build/m5b/Pairing.app/Contents/MacOS/HestiaPairing: apps/macos/Pairing/main.swift apps/macos/Pairing/Info.plist
	@mkdir -p build/m5b/Pairing.app/Contents/MacOS
	@swiftc -swift-version 6 -target arm64-apple-macos15.0 apps/macos/Pairing/main.swift -o $@
	@cp apps/macos/Pairing/Info.plist build/m5b/Pairing.app/Contents/Info.plist
	@codesign --force --sign - --options runtime build/m5b/Pairing.app
