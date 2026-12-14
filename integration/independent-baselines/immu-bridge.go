package main

/*
#include <stdint.h>
#include <stdlib.h>
*/
import "C"

import (
	"bytes"
	"context"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"os"
	"sync"
	"time"
	"unsafe"

	"github.com/codenotary/immudb/pkg/api/schema"
	immu "github.com/codenotary/immudb/pkg/client"
)

type session struct {
	client immu.ImmuClient
	pin    func(*schema.ImmutableState) error
}

var sessions sync.Map
var lock sync.Mutex
var next int64

func timeout() (context.Context, context.CancelFunc) {
	return context.WithTimeout(context.Background(), 60*time.Second)
}

func fail(out **C.char, err error) C.int {
	*out = C.CString(err.Error())
	return -1
}

//export bridge_open
func bridge_open(db, secret, state *C.char, id *C.int64_t, problem **C.char) C.int {
	password, err := os.ReadFile(C.GoString(secret))
	if err != nil {
		return fail(problem, err)
	}
	options := immu.DefaultOptions().WithAddress("127.0.0.1").WithPort(55602).WithDir(C.GoString(state))
	client := immu.NewClient().WithOptions(options)
	database := C.GoString(db)
	ctx, cancel := timeout()
	defer cancel()
	if err := client.OpenSession(ctx, []byte("immudb"), bytes.TrimSpace(password), C.GoString(db)); err != nil {
		return fail(problem, err)
	}
	lock.Lock()
	next++
	*id = C.int64_t(next)
	sessions.Store(next, session{client, func(state *schema.ImmutableState) error {
		if err := client.StateService.CacheLock(); err != nil {
			return err
		}
		defer client.StateService.CacheUnlock()
		return client.StateService.SetState(database, state)
	}})
	lock.Unlock()
	return 0
}

//export bridge_close
func bridge_close(id C.int64_t, problem **C.char) C.int {
	value, present := sessions.LoadAndDelete(int64(id))
	if !present {
		return fail(problem, fmt.Errorf("unknown immudb session"))
	}
	ctx, cancel := timeout()
	defer cancel()
	if err := value.(session).client.CloseSession(ctx); err != nil {
		return fail(problem, err)
	}
	return 0
}

func packEntries(entries []*schema.Entry) ([]byte, error) {
	var out bytes.Buffer
	for _, entry := range entries {
		if len(entry.Key) == 0 || len(entry.Key) > 256 || len(entry.Value) > 4<<20 {
			return nil, fmt.Errorf("invalid immudb response entry dimensions")
		}
		var header [6]byte
		binary.BigEndian.PutUint16(header[:2], uint16(len(entry.Key)))
		binary.BigEndian.PutUint32(header[2:], uint32(len(entry.Value)))
		out.Write(header[:])
		out.Write(entry.Key)
		out.Write(entry.Value)
	}
	return out.Bytes(), nil
}

//export bridge_call
func bridge_call(id C.int64_t, operation C.int, key, data unsafe.Pointer, keySize, dataSize C.int,
	out *unsafe.Pointer, outSize *C.int, problem **C.char) C.int {
	value, present := sessions.Load(int64(id))
	if !present {
		return fail(problem, fmt.Errorf("unknown immudb session"))
	}
	current := value.(session)
	client := current.client
	ctx, cancel := timeout()
	defer cancel()
	if keySize < 0 || keySize > 8192 || dataSize < 0 || dataSize > 4<<20 {
		return fail(problem, fmt.Errorf("invalid bridge input size"))
	}
	k := C.GoBytes(key, keySize)
	var response []byte
	var err error
	switch operation {
	case 1:
		_, err = client.Set(ctx, k, C.GoBytes(data, dataSize))
	case 2, 3:
		var entry *schema.Entry
		if operation == 2 {
			entry, err = client.Get(ctx, k)
		} else {
			entry, err = client.VerifiedGet(ctx, k)
		}
		if err == nil {
			if !bytes.Equal(entry.Key, k) {
				err = fmt.Errorf("unexpected key returned")
			} else {
				response = entry.Value
			}
		}
	case 4:
		var entries *schema.Entries
		entries, err = client.GetAll(ctx, bytes.Split(k, []byte{0}))
		if err == nil {
			response, err = packEntries(entries.Entries)
		}
	case 5:
		var state *schema.ImmutableState
		state, err = client.CurrentState(ctx)
		if err == nil {
			response, err = json.Marshal(struct {
				Tx   uint64 `json:"tx"`
				Hash string `json:"hash"`
			}{state.TxId, fmt.Sprintf("%x", state.TxHash)})
		}
	case 6:
		// Sync comes from the server configuration. Leave storage and index defaults intact.
		_, err = client.CreateDatabaseV2(ctx, string(k), &schema.DatabaseNullableSettings{})
	case 8:
		_, err = client.SetAll(ctx, &schema.SetRequest{KVs: []*schema.KeyValue{{Key: k, Value: C.GoBytes(data, dataSize)}},
			Preconditions: []*schema.Precondition{schema.PreconditionKeyMustNotExist(k)}})
	case 9:
		_, err = client.FlushIndex(ctx, 0, true)
	case 7:
		var pin struct {
			Tx   uint64
			Hash string
		}
		if err = json.Unmarshal(C.GoBytes(data, dataSize), &pin); err != nil {
			break
		}
		var hash []byte
		hash, err = hex.DecodeString(pin.Hash)
		if err != nil || len(hash) != 32 || pin.Tx == 0 {
			return fail(problem, fmt.Errorf("invalid trusted immudb state"))
		}
		err = current.pin(&schema.ImmutableState{TxId: pin.Tx, TxHash: hash})
	default:
		err = fmt.Errorf("unknown immudb operation %d", operation)
	}
	if err != nil {
		return fail(problem, err)
	}
	if len(response) > 0 {
		*out = C.CBytes(response)
		*outSize = C.int(len(response))
	}
	return 0
}

//export bridge_free
func bridge_free(ptr unsafe.Pointer) { C.free(ptr) }

func main() {}
