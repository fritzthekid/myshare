package main

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"

	"github.com/fritzthekid/myshare/internal/output"
)

func withInvoiceReader(fake func(ctx context.Context, path string) ([]byte, error)) func() {
	orig := runInvoiceReader
	runInvoiceReader = fake
	return func() { runInvoiceReader = orig }
}

const fakeInvoiceJSON = `{
  "header": {"number": "RE-1", "amount_due": "12.50", "currency": "EUR", "bic": null},
  "items": [{"pos": "1", "description": "Thing", "total": "12.50"}],
  "girocode": "BCD\n002\n1\nSCT\n\nPayee\nDE02120300000000202051\nEUR12.50\n\n\nRE-1",
  "girocode_error": null,
  "warnings": ["Note: something"]
}`

func postInvoice(t *testing.T, mux *http.ServeMux, filename string, content []byte) *httptest.ResponseRecorder {
	t.Helper()
	req := multipartRequest(t, "/s/"+testToken+"/invoice", "file", filename, content, "")
	rec := httptest.NewRecorder()
	mux.ServeHTTP(rec, req)
	return rec
}

func TestInvoiceWrongTokenReturns404(t *testing.T) {
	mux := newMux(testCfg, testToken)
	for _, req := range []*http.Request{
		httptest.NewRequest(http.MethodGet, "/s/wrong-token/invoice", nil),
		httptest.NewRequest(http.MethodPost, "/s/wrong-token/invoice", nil),
	} {
		rec := httptest.NewRecorder()
		mux.ServeHTTP(rec, req)
		if rec.Code != http.StatusNotFound {
			t.Errorf("%s %s: status = %d, want 404", req.Method, req.URL.Path, rec.Code)
		}
	}
}

func TestInvoicePageServed(t *testing.T) {
	mux := newMux(testCfg, testToken)
	rec := httptest.NewRecorder()
	mux.ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/s/"+testToken+"/invoice", nil))
	if rec.Code != http.StatusOK || !strings.Contains(rec.Body.String(), "Invoice to GiroCode") {
		t.Fatalf("status = %d, body does not contain the invoice page", rec.Code)
	}
}

func TestInvoiceSuccess(t *testing.T) {
	var gotContent []byte
	var gotPath string
	defer withInvoiceReader(func(ctx context.Context, path string) ([]byte, error) {
		gotPath = path
		gotContent, _ = os.ReadFile(path)
		return []byte(fakeInvoiceJSON), nil
	})()

	rec := postInvoice(t, newMux(testCfg, testToken), "invoice.pdf", []byte("%PDF-fake"))
	if rec.Code != http.StatusOK {
		t.Fatalf("status = %d, body = %s", rec.Code, rec.Body.String())
	}
	if string(gotContent) != "%PDF-fake" {
		t.Errorf("reader got %q", gotContent)
	}
	if _, err := os.Stat(gotPath); !errors.Is(err, os.ErrNotExist) {
		t.Errorf("temp file %s was not removed (err = %v)", gotPath, err)
	}

	var body invoiceResponse
	if err := json.Unmarshal(rec.Body.Bytes(), &body); err != nil {
		t.Fatalf("json.Unmarshal() error = %v", err)
	}
	if body.Header["number"] == nil || *body.Header["number"] != "RE-1" {
		t.Errorf("header.number = %v", body.Header["number"])
	}
	if len(body.Items) != 1 || len(body.Warnings) != 1 {
		t.Errorf("items = %v, warnings = %v", body.Items, body.Warnings)
	}
	png, err := base64.StdEncoding.DecodeString(body.QRPNGBase64)
	if err != nil || len(png) < len(pngMagic) || string(png[:len(pngMagic)]) != string(pngMagic) {
		t.Errorf("qr_png_base64 does not decode to a PNG (err = %v)", err)
	}
}

func TestInvoiceWithoutGiroCodeHasNoQR(t *testing.T) {
	defer withInvoiceReader(func(ctx context.Context, path string) ([]byte, error) {
		return []byte(`{"header": {}, "items": [], "girocode": null,
		  "girocode_error": "Currency is 'CHF'", "warnings": []}`), nil
	})()

	rec := postInvoice(t, newMux(testCfg, testToken), "invoice.xml", []byte("<x/>"))
	if rec.Code != http.StatusOK {
		t.Fatalf("status = %d, body = %s", rec.Code, rec.Body.String())
	}
	var body invoiceResponse
	if err := json.Unmarshal(rec.Body.Bytes(), &body); err != nil {
		t.Fatalf("json.Unmarshal() error = %v", err)
	}
	if body.QRPNGBase64 != "" || body.GiroCodeError == nil {
		t.Errorf("qr = %q, girocode_error = %v", body.QRPNGBase64, body.GiroCodeError)
	}
}

func TestInvoiceRejectedReturns422(t *testing.T) {
	defer withInvoiceReader(func(ctx context.Context, path string) ([]byte, error) {
		return nil, &invoiceRejectedError{Msg: path + " has no embedded files"}
	})()

	rec := postInvoice(t, newMux(testCfg, testToken), "x.pdf", []byte("%PDF-"))
	if rec.Code != http.StatusUnprocessableEntity {
		t.Fatalf("status = %d, want 422", rec.Code)
	}
	if !strings.Contains(rec.Body.String(), `"x.pdf has no embedded files"`) {
		t.Errorf("body = %s", rec.Body.String())
	}
}

func TestInvoiceReaderMissingReturns503(t *testing.T) {
	origPython := invoicePython
	invoicePython = "/nonexistent/python3"
	t.Cleanup(func() { invoicePython = origPython })

	rec := postInvoice(t, newMux(testCfg, testToken), "x.pdf", []byte("%PDF-"))
	if rec.Code != http.StatusServiceUnavailable {
		t.Fatalf("status = %d, want 503", rec.Code)
	}
}

func TestInvoiceEmptyFileReturns400(t *testing.T) {
	rec := postInvoice(t, newMux(testCfg, testToken), "x.pdf", []byte{})
	if rec.Code != http.StatusBadRequest {
		t.Fatalf("status = %d, want 400", rec.Code)
	}
}

// End-to-end with the real tools/invoice/invoice_reader.py and the sample
// PDF; skipped if python3 with lxml/pypdf is not available.
func TestInvoiceRealReaderWithSamplePDF(t *testing.T) {
	if err := exec.Command("python3", "-I", "-c", "import lxml, pypdf").Run(); err != nil {
		t.Skip("python3 with lxml and pypdf not available")
	}
	reader, _ := filepath.Abs("../../tools/invoice/invoice_reader.py")
	pdf, err := os.ReadFile("../../tools/invoice/tests/fixtures/invoice.pdf")
	if err != nil {
		t.Fatalf("sample PDF: %v", err)
	}
	origPython, origReader := invoicePython, invoiceReader
	invoicePython, invoiceReader = "python3", reader
	t.Cleanup(func() { invoicePython, invoiceReader = origPython, origReader })

	mux := newMux(testCfg, testToken)
	rec := postInvoice(t, mux, "invoice.pdf", pdf)
	if rec.Code != http.StatusOK {
		t.Fatalf("status = %d, body = %s", rec.Code, rec.Body.String())
	}
	var body invoiceResponse
	if err := json.Unmarshal(rec.Body.Bytes(), &body); err != nil {
		t.Fatalf("json.Unmarshal() error = %v", err)
	}
	if body.GiroCode == nil || !strings.HasSuffix(*body.GiroCode, "\nRechnung RE-2026-0042 Fenster") {
		t.Errorf("girocode = %v", body.GiroCode)
	}
	if body.QRPNGBase64 == "" {
		t.Error("no QR code")
	}

	rec = postInvoice(t, mux, "photo.jpg", []byte("\xff\xd8\xff not an invoice"))
	if rec.Code != http.StatusUnprocessableEntity || !strings.Contains(rec.Body.String(), "Neither a PDF nor valid XML") {
		t.Errorf("non-invoice: status = %d, body = %s", rec.Code, rec.Body.String())
	}
}

const validGiroCode = "BCD\n002\n1\nSCT\n\nMuster Handwerk GmbH\nDE02120300000000202051\nEUR1249.50\n\n\nRechnung RE-1"

func postDisplay(t *testing.T, body string) *httptest.ResponseRecorder {
	t.Helper()
	req := httptest.NewRequest(http.MethodPost, "/s/"+testToken+"/invoice/display", strings.NewReader(body))
	req.Header.Set("Content-Type", "application/json")
	rec := httptest.NewRecorder()
	newMux(testCfg, testToken).ServeHTTP(rec, req)
	return rec
}

func displayJSON(girocode string) string {
	b, _ := json.Marshal(displayRequest{GiroCode: girocode})
	return string(b)
}

// withDisplayHook installs a hook script that records "<png-path>|<text>|<png magic ok>".
func withDisplayHook(t *testing.T, script string) string {
	t.Helper()
	origDir, origHook := output.Dir, output.Hook
	output.Dir = t.TempDir()
	t.Cleanup(func() { output.Dir, output.Hook = origDir, origHook })
	hookLog := filepath.Join(t.TempDir(), "hook.log")
	hook := filepath.Join(t.TempDir(), "hook.sh")
	if script == "" {
		script = "#!/bin/sh\nmagic=$(head -c 4 \"$1\" | tail -c 3)\nprintf '%s|%s' \"$2\" \"$magic\" > \"" + hookLog + "\"\n"
	}
	if err := os.WriteFile(hook, []byte(script), 0o755); err != nil {
		t.Fatalf("WriteFile(hook) error = %v", err)
	}
	output.Hook = hook
	return hookLog
}

func TestGirocodeCaption(t *testing.T) {
	if c, ok := girocodeCaption(validGiroCode); !ok || c != "1249.50 EUR\nMuster Handwerk\nGmbH" {
		t.Errorf("caption = %q, ok = %v", c, ok)
	}
	for _, bad := range []string{
		"", "https://example.com", "BCD\n002\n1\nSCT",
		strings.Replace(validGiroCode, "EUR1249.50", "CHF1249.50", 1),
		strings.Replace(validGiroCode, "Muster Handwerk GmbH", "", 1),
		validGiroCode + strings.Repeat("x", 300),
	} {
		if _, ok := girocodeCaption(bad); ok {
			t.Errorf("girocodeCaption(%q) accepted", bad)
		}
	}
}

func TestInvoiceDisplayCallsHook(t *testing.T) {
	hookLog := withDisplayHook(t, "")
	rec := postDisplay(t, displayJSON(validGiroCode))
	if rec.Code != http.StatusOK {
		t.Fatalf("status = %d, body = %s", rec.Code, rec.Body.String())
	}
	got, err := os.ReadFile(hookLog)
	if err != nil {
		t.Fatalf("hook not called: %v", err)
	}
	if string(got) != "1249.50 EUR\nMuster Handwerk\nGmbH|PNG" {
		t.Errorf("hook saw %q", got)
	}
}

func TestInvoiceDisplayRejectsNonGiroCode(t *testing.T) {
	hookLog := withDisplayHook(t, "")
	for _, body := range []string{`{"girocode": "https://evil.example"}`, `not json`} {
		if rec := postDisplay(t, body); rec.Code != http.StatusBadRequest {
			t.Errorf("%s: status = %d, want 400", body, rec.Code)
		}
	}
	if _, err := os.Stat(hookLog); err == nil {
		t.Error("hook must not be called for invalid input")
	}
}

func TestInvoiceDisplayWithoutHookReturns503(t *testing.T) {
	origHook := output.Hook
	output.Hook = ""
	t.Cleanup(func() { output.Hook = origHook })
	if rec := postDisplay(t, displayJSON(validGiroCode)); rec.Code != http.StatusServiceUnavailable {
		t.Fatalf("status = %d, want 503", rec.Code)
	}
}

func TestInvoiceDisplayHookFailureReturns502(t *testing.T) {
	withDisplayHook(t, "#!/bin/sh\nexit 255\n")
	if rec := postDisplay(t, displayJSON(validGiroCode)); rec.Code != http.StatusBadGateway {
		t.Fatalf("status = %d, want 502", rec.Code)
	}
}

func TestInvoiceResponseReportsDisplayAvailability(t *testing.T) {
	defer withInvoiceReader(func(ctx context.Context, path string) ([]byte, error) {
		return []byte(fakeInvoiceJSON), nil
	})()
	for _, hook := range []string{"", "/some/hook"} {
		origHook := output.Hook
		output.Hook = hook
		rec := postInvoice(t, newMux(testCfg, testToken), "invoice.pdf", []byte("%PDF-"))
		output.Hook = origHook
		var body invoiceResponse
		if err := json.Unmarshal(rec.Body.Bytes(), &body); err != nil {
			t.Fatalf("json.Unmarshal() error = %v", err)
		}
		if body.DisplayAvailable != (hook != "") {
			t.Errorf("hook %q: display_available = %v", hook, body.DisplayAvailable)
		}
	}
}

func TestWrapWords(t *testing.T) {
	for _, tc := range []struct{ in, want string }{
		{"Muster Handwerk GmbH", "Muster Handwerk\nGmbH"},
		{"Short", "Short"},
		{"Müller & Söhne Bauunternehmung", "Müller & Söhne\nBauunternehmung"},
		{"Donaudampfschifffahrtsgesellschaft", "Donaudampfschif\nffahrtsgesellsc\nhaft"},
		{"A very long company name that goes on and on", "A very long\ncompany name\nthat goes on..."},
	} {
		if got := wrapWords(tc.in, 15, 3); got != tc.want {
			t.Errorf("wrapWords(%q) = %q, want %q", tc.in, got, tc.want)
		}
	}
}
