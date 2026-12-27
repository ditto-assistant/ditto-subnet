module github.com/ditto-assistant/dittobench-api

go 1.27.3

require (
	github.com/ChainSafe/go-schnorrkel v1.1.1
	github.com/ditto-assistant/dittobench-datagen v0.13.2
	github.com/google/uuid v1.6.0
	github.com/mr-tron/base58 v1.3.1
	github.com/smacker/go-tree-sitter v0.0.0-20240827094217-dd81d9e9be82
	golang.org/x/crypto v0.62.0
	golang.org/x/sys v0.51.0
	golang.org/x/text v0.45.0
)

require (
	github.com/cosmos/go-bip39 v1.0.0 // indirect
	github.com/gtank/merlin v0.1.1 // indirect
	github.com/gtank/ristretto255 v0.1.2 // indirect
	github.com/mimoo/StrobeGo v0.0.0-20220103164710-9a04d6ca976b // indirect
)

replace github.com/ditto-assistant/dittobench-datagen => ../../research/dittobench-datagen
