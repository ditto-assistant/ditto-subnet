package inference

import (
	"crypto/ed25519"
	"encoding/base64"
	"encoding/hex"
	"testing"
	"time"

	schnorrkel "github.com/ChainSafe/go-schnorrkel"
	"github.com/google/uuid"
	"github.com/mr-tron/base58"
	"golang.org/x/crypto/blake2b"
)

// ss58Encode is the test-side inverse of ss58Decode (format 42, the
// substrate generic prefix Bittensor uses).
func ss58Encode(pub [32]byte) string {
	data := append([]byte{42}, pub[:]...)
	hasher, _ := blake2b.New512(nil)
	hasher.Write([]byte("SS58PRE"))
	hasher.Write(data)
	sum := hasher.Sum(nil)
	return base58.Encode(append(data, sum[0], sum[1]))
}

func TestSr25519RoundTrip(t *testing.T) {
	secret, pub, err := schnorrkel.GenerateKeypair()
	if err != nil {
		t.Fatalf("keypair: %v", err)
	}
	hotkey := ss58Encode(pub.Encode())
	grantID := uuid.New()
	nonce := uuid.New()
	requestedAt := time.Now().UTC()
	message := exchangeMessage(hotkey, grantID, "A_43-char-broker-key-a_b_c_d_e_f_g_h_i_j_k=", nonce, requestedAt)

	sig, err := secret.Sign(schnorrkel.NewSigningContext([]byte("substrate"), message))
	if err != nil {
		t.Fatalf("sign: %v", err)
	}
	encoded := sig.Encode()
	sigHex := hex.EncodeToString(encoded[:])

	if !verifySr25519(hotkey, message, sigHex) {
		t.Fatal("valid signature must verify")
	}
	if verifySr25519(hotkey, append(message, 'x'), sigHex) {
		t.Fatal("tampered message must not verify")
	}
	otherSecret, _, _ := schnorrkel.GenerateKeypair()
	otherSig, _ := otherSecret.Sign(schnorrkel.NewSigningContext([]byte("substrate"), message))
	otherEncoded := otherSig.Encode()
	if verifySr25519(hotkey, message, hex.EncodeToString(otherEncoded[:])) {
		t.Fatal("wrong key must not verify")
	}
	if verifySr25519(hotkey, message, "zz") {
		t.Fatal("malformed hex must not verify")
	}
	if verifySr25519("not-an-address", message, sigHex) {
		t.Fatal("malformed ss58 must not verify")
	}
}

func TestProxyMessageAndEd25519(t *testing.T) {
	pub, priv, err := ed25519.GenerateKey(nil)
	if err != nil {
		t.Fatalf("ed25519: %v", err)
	}
	stored := trimBase64Padding(base64.URLEncoding.EncodeToString(pub))
	decoded, err := decodeBrokerPublicKey(stored)
	if err != nil {
		t.Fatalf("decode broker key: %v", err)
	}
	grantID := uuid.New()
	nonce := uuid.New()
	requestedAt := time.Date(2026, 8, 13, 9, 30, 0, 500000000, time.UTC)
	body := []byte(`{"messages":[]}`)
	message := proxyMessage(grantID, 3, nonce, requestedAt, body)
	wantPrefix := "ditto-inference:v1:" + grantID.String() + ":3:" + nonce.String() + ":2026-08-13T09:30:00.500000+00:00:"
	if string(message[:len(wantPrefix)]) != wantPrefix {
		t.Fatalf("proxy message shape: %q", message)
	}
	sig := ed25519.Sign(priv, message)
	proof := trimBase64Padding(base64.URLEncoding.EncodeToString(sig))
	rawProof, err := decodeProof(proof)
	if err != nil {
		t.Fatalf("decode proof: %v", err)
	}
	if !ed25519.Verify(decoded, message, rawProof) {
		t.Fatal("proof must verify")
	}
	if _, err := decodeBrokerPublicKey("short"); err == nil {
		t.Fatal("short key must fail")
	}
}
