#!/usr/bin/env python3

import argparse
import datetime
import json
import socket
import time

import numpy as np

DATACODE = 33
DATACHAR = 1
DATASHORT = 2
DATAINT = 3
DATAFLOAT = 4
DATADOUBLE = 8
DATASTRING = 9
DATALONG = 10
DATAUCHAR = 16
DATAUSHORT = 17
DATAUINT = 18
DATAULONG = 19
DATAMAP = 255

DTYPE_CODES = {
    DATACHAR: np.int8,
    DATASHORT: np.int16,
    DATAINT: np.int32,
    DATAFLOAT: np.float32,
    DATADOUBLE: np.float64,
    DATASTRING: str,
    DATALONG: np.int64,
    DATAUCHAR: np.uint8,
    DATAUSHORT: np.uint16,
    DATAUINT: np.uint32,
    DATAULONG: np.uint64,
}

TIMEOUT = datetime.timedelta(seconds=60)
RESTART_DELAY = 5
JSON_BIND_HOST = "127.0.0.1"


class UnsupportedDataTypeError(ValueError):
    pass


def recv_dtype(sock, dtype, nitems=1):
    if dtype == str:
        if nitems == 1:
            return recv_str(sock)
        return np.asarray([recv_str(sock) for _ in range(int(nitems))])

    nbytes = np.dtype(dtype).itemsize * int(nitems)
    data = bytearray()
    while len(data) < nbytes:
        chunk = sock.recv(nbytes - len(data))
        if not chunk:
            raise ConnectionError("Socket closed while reading numeric data")
        data.extend(chunk)

    data = np.frombuffer(data, dtype=dtype, count=int(nitems))
    if nitems == 1:
        return data[0]
    return data


def recv_data_type(sock, field_name, field_kind):
    data_type_code = int(recv_dtype(sock, np.uint8))
    try:
        return DTYPE_CODES[data_type_code]
    except KeyError as error:
        raise UnsupportedDataTypeError(
            f"unsupported DMAP data type {data_type_code} for {field_kind} {field_name!r}"
        ) from error


def recv_str(sock):
    data = bytearray()
    while True:
        char = sock.recv(1)
        if not char:
            raise ConnectionError("Socket closed while reading a string")
        if char == b"\0":
            return data.decode("utf-8")
        data.extend(char)


def readPacket(sock):
    timeout = False
    scalars = {}
    vectors = {}

    datacode = recv_dtype(sock, np.int32)
    starttime = datetime.datetime.now()
    while datacode != 65537:
        datacode = recv_dtype(sock, np.int32)
        if datetime.datetime.now() - starttime > TIMEOUT:
            timeout = True
            break

    if not timeout:
        record_size = int(recv_dtype(sock, np.int32))
        if record_size < 16:
            raise ValueError(f"invalid DMAP record size: {record_size}")
        snum = recv_dtype(sock, np.int32)
        anum = recv_dtype(sock, np.int32)

        for _ in range(snum):
            name = recv_str(sock)
            dtype = recv_data_type(sock, name, "scalar")
            scalars[name] = recv_dtype(sock, dtype)

        for _ in range(anum):
            name = recv_str(sock)
            dtype = recv_data_type(sock, name, "vector")
            ndims = int(recv_dtype(sock, np.int32))
            if ndims < 1:
                raise ValueError(f"invalid dimension count {ndims} for vector {name!r}")
            dims = np.atleast_1d(recv_dtype(sock, np.int32, ndims))
            payload = recv_dtype(sock, dtype, int(np.prod(dims)))
            vectors[name] = np.reshape(payload, tuple(dims[::-1]))

    return scalars, vectors, timeout


def createjson(scalars, vectors):
    json_payload = {}
    for scalar, payload in scalars.items():
        json_payload[scalar] = payload if isinstance(payload, str) else payload.item()

    for vector, payload in vectors.items():
        json_payload[vector] = payload.tolist()

    return json.dumps(json_payload)


def main(host, port, port_json_serve):
    s_json = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    json_conn = None
    try:
        s_json.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s_json.bind((JSON_BIND_HOST, port_json_serve))
        s_json.listen(10)
        print(
            f"Waiting for JSON reader on {JSON_BIND_HOST}:{port_json_serve}...",
            flush=True,
        )
        json_conn, json_addr = s_json.accept()
        print(f"JSON reader connected from {json_addr}", flush=True)

        while True:
            try:
                with socket.create_connection((host, port)) as dmap_socket:
                    dmap_socket.settimeout(60.0)
                    print(f"Connected to DMAP feed at {host}:{port}", flush=True)
                    while True:
                        try:
                            scalars, vectors, timeout = readPacket(dmap_socket)
                        except UnsupportedDataTypeError as error:
                            print(f"{error}; reconnecting to DMAP feed", flush=True)
                            break
                        except (OSError, UnicodeError, ValueError) as error:
                            print(
                                f"Invalid or interrupted DMAP record: {error}; "
                                "reconnecting to feed",
                                flush=True,
                            )
                            break

                        if timeout:
                            print(
                                "Timed out while searching for a DMAP record; "
                                "reconnecting to feed",
                                flush=True,
                            )
                            break

                        json_str = createjson(scalars, vectors)
                        try:
                            json_conn.sendall((json_str + "\n").encode("utf-8"))
                        except (BrokenPipeError, ConnectionResetError) as error:
                            print(
                                f"JSON reader disconnected: {error}; waiting for reconnect",
                                flush=True,
                            )
                            json_conn.close()
                            json_conn, json_addr = s_json.accept()
                            print(f"JSON reader reconnected from {json_addr}", flush=True)
            except OSError as error:
                print(
                    f"Could not connect to DMAP feed at {host}:{port}: {error}",
                    flush=True,
                )
            time.sleep(RESTART_DELAY)
    except KeyboardInterrupt:
        print("\nStopped reading.")
    finally:
        if json_conn:
            json_conn.close()
        s_json.close()


def parse_port(value):
    try:
        port = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("port must be an integer") from error
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("port must be between 1 and 65535")
    return port


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Forward a DMAP TCP feed as newline-delimited JSON.")
    parser.add_argument("HOST", help="DMAP feed hostname or IP address")
    parser.add_argument("PORT", type=parse_port, help="DMAP feed TCP port")
    parser.add_argument("PORT_JSON_SERVE", type=parse_port, help="local JSON server port")
    args = parser.parse_args()
    main(args.HOST, args.PORT, args.PORT_JSON_SERVE)
