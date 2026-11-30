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
