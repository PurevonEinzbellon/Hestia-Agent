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
