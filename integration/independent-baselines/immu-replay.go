package main

import (
	"bufio"
	"bytes"
	"compress/zlib"
	"context"
	"encoding/binary"
	"encoding/csv"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strconv"
	"time"

	immu "github.com/codenotary/immudb/pkg/client"
)

type record struct{ key, data []byte }

func require(err error) {
	if err != nil {
		panic(err)
	}
}
func pair(key []byte, ms float64, kind string) []string {
	return []string{kind, string(key), strconv.FormatFloat(ms, 'f', 6, 64)}
}
func milliseconds(start time.Time) float64 {
	return float64(time.Since(start)) / float64(time.Millisecond)
}

func main() {
	if len(os.Args) != 5 {
		panic("usage: immu-replay FIXTURE RESULTS STATE_DIR PASSWORD_FILE")
	}
	data, out, stateDir, secret := os.Args[1], os.Args[2], os.Args[3], os.Args[4]
	password, err := os.ReadFile(secret)
	require(err)
	input, err := os.Open(filepath.Join(data, "transport.bin"))
	require(err)
	defer input.Close()
	reader := bufio.NewReader(input)
	var rows []record
	for {
		var kl uint16
		if err = binary.Read(reader, binary.BigEndian, &kl); err == io.EOF {
			break
		}
		require(err)
		var dl uint32
		require(binary.Read(reader, binary.BigEndian, &dl))
		if kl == 0 || kl > 256 || dl == 0 || dl > 4<<20 {
			panic("invalid transport frame")
		}
		key, payload := make([]byte, int(kl)), make([]byte, int(dl))
		_, err = io.ReadFull(reader, key)
		require(err)
		_, err = io.ReadFull(reader, payload)
		require(err)
		rows = append(rows, record{key, payload})
	}
	if len(rows) != 3602 {
		panic("unexpected fixture count")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 8*time.Minute)
	defer cancel()
	options := immu.DefaultOptions().WithAddress("127.0.0.1").WithPort(55602).WithDir(stateDir)
	c := immu.NewClient().WithOptions(options)
	require(c.OpenSession(ctx, []byte("immudb"), bytes.TrimSpace(password), "defaultdb"))
	defer c.CloseSession(ctx)
	prior, err := c.CurrentState(ctx)
	require(err)
	if prior.TxId != 0 {
		panic("benchmark requires a fresh immudb database")
	}
	raw, err := os.OpenFile(filepath.Join(out, "immudb-requests.csv"), os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0644)
	require(err)
	defer raw.Close()
	csvw := csv.NewWriter(raw)
	require(csvw.Write([]string{"operation", "key", "ms"}))
	var publishedMS, readMS float64
	for _, item := range rows {
		started := time.Now()
		_, err := c.VerifiedSet(ctx, item.key, item.data)
		ms := milliseconds(started)
		require(err)
		publishedMS += ms
		require(csvw.Write(pair(item.key, ms, "verified_set")))
	}
	pinned, err := c.CurrentState(ctx)
	require(err)
	if pinned.TxId != uint64(len(rows)) {
		panic("native tip does not match fixture")
	}
	received, err := os.OpenFile(filepath.Join(out, "immudb-actual.jsonl"), os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0644)
	require(err)
	defer received.Close()
	buf := bufio.NewWriterSize(received, 1<<20)
	for _, item := range rows {
		started := time.Now()
		v, err := c.VerifiedGet(ctx, item.key)
		ms := milliseconds(started)
		require(err)
		if !bytes.Equal(v.Value, item.data) {
			panic("server payload differs from fixture")
		}
		readMS += ms
		require(csvw.Write(pair(item.key, ms, "verified_get")))
		inflater, err := zlib.NewReader(bytes.NewReader(v.Value))
		require(err)
		_, err = io.Copy(buf, inflater)
		require(err)
		require(inflater.Close())
	}
	require(buf.Flush())
	csvw.Flush()
	require(csvw.Error())
	observed, err := c.CurrentState(ctx)
	require(err)
	if observed.TxId != pinned.TxId || !bytes.Equal(observed.TxHash, pinned.TxHash) {
		panic("native tip changed during audit")
	}
	json.NewEncoder(os.Stdout).Encode(map[string]interface{}{"versions": len(rows),
		"verified_publish_ms": publishedMS, "verified_retrieval_ms": readMS,
		"native_tip_tx": pinned.TxId, "native_tip_hash": fmt.Sprintf("%x", pinned.TxHash)})
}
