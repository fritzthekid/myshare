package main

// Invoice -> GiroCode: an uploaded ZUGFeRD/Factur-X invoice (PDF with
// embedded XML, or the XML itself) is handed to
// tools/invoice/invoice_reader.py (--json). The page then shows the invoice
// data and the GiroCode (EPC QR) to scan with a banking app.
//
// The invoice is NOT uploaded to Nextcloud; it only lives in a temp file for
// the duration of the request.
//
// POST /s/{token}/invoice/display then shows such a GiroCode on the display
// behind MYSHARE_DISPLAY_HOOK (Raspberry Pi via toraspi.sh, or cloudweb).

import (
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"io"
	"log"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"time"

	"github.com/fritzthekid/myshare/internal/output"
	"github.com/fritzthekid/myshare/internal/qrview"
)

// Invoices are small; 20 MiB still covers scanned-in PDFs with images.
const maxInvoiceBytes = 20 << 20

const invoiceReaderTimeout = 30 * time.Second

// Overridable via MYSHARE_PYTHON / MYSHARE_INVOICE_READER (see main).
var (
	invoicePython = "python3"
	invoiceReader = "/usr/local/lib/myshare/invoice_reader.py"
)

// As a function variable so tests can replace it with a fake.
var runInvoiceReader = runInvoiceReaderCmd

// invoiceRejectedError means the reader ran but refused the file (not a
// ZUGFeRD/Factur-X invoice, UBL, broken PDF, ...). Msg is meant for the user.
type invoiceRejectedError struct{ Msg string }

func (e *invoiceRejectedError) Error() string { return e.Msg }

// invoiceResult mirrors the JSON written by invoice_reader.py --json.
type invoiceResult struct {
	Header        map[string]*string   `json:"header"`
	Items         []map[string]*string `json:"items"`
	GiroCode      *string              `json:"girocode"`
	GiroCodeError *string              `json:"girocode_error"`
	Warnings      []string             `json:"warnings"`
}

type invoiceResponse struct {
	invoiceResult
	QRPNGBase64 string `json:"qr_png_base64,omitempty"`
	// DisplayAvailable tells the page whether to offer "Show on display".
	DisplayAvailable bool `json:"display_available"`
}

// The display hook may ssh to the Pi; don't let a hanging connection block
// the request forever.
const displayTimeout = 20 * time.Second

// GiroCode size on the display: the code is much denser than a share link,
// and 320 px is the height of the usual 480x320 SPI panel.
const displayQRSize = 320

// EPC069-12 limit, same as EPC_MAX_BYTES in invoice_reader.py.
const epcMaxBytes = 331

type displayRequest struct {
	GiroCode string `json:"girocode"`
}

// girocodeCaption checks that s looks like an EPC QR text (as produced by
// invoice_reader.py) and returns a short caption for the display: amount
// and payee. The client sends the GiroCode back, so it is validated again
// here instead of being trusted.
func girocodeCaption(s string) (string, bool) {
	lines := strings.Split(s, "\n")
	if len(s) > epcMaxBytes || len(lines) < 10 || len(lines) > 12 ||
		lines[0] != "BCD" || lines[3] != "SCT" || lines[5] == "" || !strings.HasPrefix(lines[7], "EUR") {
		return "", false
	}
	amount := strings.TrimPrefix(lines[7], "EUR")
	if amount == "" {
		return "", false
	}
	return amount + " EUR\n" + wrapWords(lines[5], captionWidth, captionLines), true
}

// The text column next to the QR code (raspi/scripts/toraspi.sh: 180 px at
// 20 pt) fits about 15 characters per line.
const (
	captionWidth = 15
	captionLines = 3
)

// wrapWords breaks s into lines of at most width runes at spaces (hard
// breaks for longer words) and keeps at most maxLines lines, marking a cut
// with "...".
func wrapWords(s string, width, maxLines int) string {
	var lines []string
	cur := ""
	for _, word := range strings.Fields(s) {
		for len([]rune(word)) > width {
			if cur != "" {
				lines, cur = append(lines, cur), ""
			}
			r := []rune(word)
			lines, word = append(lines, string(r[:width])), string(r[width:])
		}
		switch {
		case cur == "":
			cur = word
		case len([]rune(cur))+1+len([]rune(word)) <= width:
			cur += " " + word
		default:
			lines, cur = append(lines, cur), word
		}
	}
	if cur != "" {
		lines = append(lines, cur)
	}
	if len(lines) > maxLines {
		lines = lines[:maxLines]
		last := []rune(lines[maxLines-1])
		if len(last) > width-3 {
			last = last[:width-3]
		}
		lines[maxLines-1] = string(last) + "..."
	}
	return strings.Join(lines, "\n")
}

func handleInvoiceDisplay(w http.ResponseWriter, r *http.Request) {
	var req displayRequest
	if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 4096)).Decode(&req); err != nil {
		writeJSON(w, http.StatusBadRequest, errorResponse{Error: "Invalid request"})
		return
	}
	caption, ok := girocodeCaption(req.GiroCode)
	if !ok {
		writeJSON(w, http.StatusBadRequest, errorResponse{Error: "Not a valid GiroCode"})
		return
	}
	png, err := qrview.PNGBytesSize(req.GiroCode, displayQRSize)
	if err != nil {
		log.Printf("ERROR: GiroCode QR generation failed: %v", err)
		writeJSON(w, http.StatusInternalServerError, errorResponse{Error: "QR code generation failed"})
		return
	}

	ctx, cancel := context.WithTimeout(r.Context(), displayTimeout)
	defer cancel()
	if err := output.Display(ctx, png, caption); err != nil {
		if errors.Is(err, output.ErrNoDisplay) {
			writeJSON(w, http.StatusServiceUnavailable, errorResponse{Error: "No display configured on the server"})
			return
		}
		log.Printf("ERROR: GiroCode display: %v", err)
		writeJSON(w, http.StatusBadGateway, errorResponse{Error: "Display could not be reached"})
		return
	}
	writeJSON(w, http.StatusOK, struct {
		OK bool `json:"ok"`
	}{true})
}

func runInvoiceReaderCmd(ctx context.Context, path string) ([]byte, error) {
	// -I: ignore PYTHON* env vars and the user site directory.
	cmd := exec.CommandContext(ctx, invoicePython, "-I", invoiceReader, path, "--json")
	var stderr bytes.Buffer
	cmd.Stderr = &stderr
	out, err := cmd.Output()
	if err == nil {
		return out, nil
	}
	var exitErr *exec.ExitError
	if errors.As(err, &exitErr) && ctx.Err() == nil {
		msg := lastLine(stderr.String())
		if msg == "" {
			msg = "The invoice could not be read"
		}
		return nil, &invoiceRejectedError{Msg: msg}
	}
	if ctx.Err() != nil {
		return nil, ctx.Err()
	}
	return nil, err
}

func lastLine(s string) string {
	lines := strings.Split(strings.TrimSpace(s), "\n")
	return strings.TrimSpace(lines[len(lines)-1])
}

func handleInvoice(w http.ResponseWriter, r *http.Request) {
	r.Body = http.MaxBytesReader(w, r.Body, maxInvoiceBytes)
	if err := r.ParseMultipartForm(maxInvoiceBytes); err != nil {
		writeJSON(w, http.StatusBadRequest, errorResponse{Error: "File too large or invalid request"})
		return
	}
	file, fileHeader, err := r.FormFile("file")
	if err != nil {
		writeJSON(w, http.StatusBadRequest, errorResponse{Error: "No file received"})
		return
	}
	defer file.Close()

	data, err := io.ReadAll(file)
	if err != nil {
		writeJSON(w, http.StatusBadRequest, errorResponse{Error: "File could not be read"})
		return
	}
	if len(data) == 0 {
		writeJSON(w, http.StatusBadRequest, errorResponse{Error: "File is empty"})
		return
	}

	tmp, err := os.CreateTemp("", "myshare-invoice-*")
	if err != nil {
		log.Printf("ERROR: invoice temp file: %v", err)
		writeJSON(w, http.StatusInternalServerError, errorResponse{Error: "Internal error"})
		return
	}
	defer os.Remove(tmp.Name())
	_, werr := tmp.Write(data)
	if cerr := tmp.Close(); werr == nil {
		werr = cerr
	}
	if werr != nil {
		log.Printf("ERROR: invoice temp file: %v", werr)
		writeJSON(w, http.StatusInternalServerError, errorResponse{Error: "Internal error"})
		return
	}

	ctx, cancel := context.WithTimeout(r.Context(), invoiceReaderTimeout)
	defer cancel()
	out, err := runInvoiceReader(ctx, tmp.Name())
	if err != nil {
		var rejected *invoiceRejectedError
		if errors.As(err, &rejected) {
			// Don't leak the server's temp path; name the uploaded file instead.
			name := filepath.Base(fileHeader.Filename)
			if name == "." || name == string(filepath.Separator) {
				name = "The file"
			}
			msg := strings.ReplaceAll(rejected.Msg, tmp.Name(), name)
			writeJSON(w, http.StatusUnprocessableEntity, errorResponse{Error: msg})
			return
		}
		log.Printf("ERROR: invoice reader (%s %s): %v", invoicePython, invoiceReader, err)
		writeJSON(w, http.StatusServiceUnavailable, errorResponse{Error: "Invoice reader is not available on the server"})
		return
	}

	var res invoiceResult
	if err := json.Unmarshal(out, &res); err != nil {
		log.Printf("ERROR: invoice reader returned invalid JSON: %v", err)
		writeJSON(w, http.StatusInternalServerError, errorResponse{Error: "Invoice reader returned invalid data"})
		return
	}

	resp := invoiceResponse{invoiceResult: res, DisplayAvailable: output.Hook != ""}
	if res.GiroCode != nil {
		png, err := qrview.PNGBytes(*res.GiroCode)
		if err != nil {
			log.Printf("ERROR: GiroCode QR generation failed: %v", err)
			writeJSON(w, http.StatusInternalServerError, errorResponse{Error: "QR code generation failed"})
			return
		}
		resp.QRPNGBase64 = base64.StdEncoding.EncodeToString(png)
	}
	writeJSON(w, http.StatusOK, resp)
}
