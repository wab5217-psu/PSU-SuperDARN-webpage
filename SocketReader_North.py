#!/usr/bin/env python3

import asyncio
from curses import error
import json
import socket
import threading
import time
import datetime as dt
from pathlib import Path

from aiohttp import web
import numpy as np
import pydarn
from matplotlib.colors import to_hex, to_rgba
from radar_fov import radarFov
from vel_col_cmap import vel_col
from pwr_col_cmap import pwr_col
from websocket_history import SQLiteWebSocketHistory, decode_history_payload
from websocket_security import is_allowed_websocket_origin

_v_color_map = vel_col(groundscat=True)
_p_color_map = pwr_col()
v_cmap = [to_hex(_v_color_map(index / _v_color_map.N)) for index in range(_v_color_map.N)]
p_cmap = [to_hex(_p_color_map(index / _p_color_map.N)) for index in range(_p_color_map.N)]

vscale = [-1000,1000]
pscale = [0,40]

MAX_CELL_DIAMETER_KM = 200.0
EARTH_RADIUS_KM = 6371.0088

WEBHOST = "0.0.0.0"
WEBPORT = 8765
_websocket_loop = None
_websocket_clients = set()
_websocket_replay_states = {}
_fov_outline_messages = {}
_fov_outline_lock = threading.Lock()
_websocket_history = SQLiteWebSocketHistory(
	Path(__file__).resolve().parent
	/ "logs"
	/ f"{Path(__file__).stem}_history.sqlite3"
)


async def websocket_handler(request):
	if not is_allowed_websocket_origin(
		request.headers.get("Origin"),
		request.host,
	):
		raise web.HTTPForbidden(text="WebSocket origin is not allowed")
	websocket = web.WebSocketResponse()
	await websocket.prepare(request)
	history_connection, history_cursor, history_through = (
		_websocket_history.open_snapshot()
	)
	_websocket_clients.add(websocket)
	_websocket_replay_states[websocket] = {
		"through": history_through,
		"pending": [],
	}
	try:
		with _fov_outline_lock:
			outline_messages = tuple(_fov_outline_messages.values())
		for message in outline_messages:
			await websocket.send_str(message)
		while rows := history_cursor.fetchmany(64):
			for _, payload in rows:
				await websocket.send_str(decode_history_payload(payload))
		while True:
			replay_state = _websocket_replay_states.get(websocket)
			if replay_state is None:
				break
			pending_messages = replay_state["pending"]
			replay_state["pending"] = []
			if not pending_messages:
				_websocket_replay_states.pop(websocket, None)
				break
			pending_messages.sort(
				key=lambda entry: entry[0] if entry[0] is not None else -1
			)
			for _, message in pending_messages:
				await websocket.send_str(message)
		history_cursor.close()
		history_connection.close()
		history_cursor = None
		history_connection = None
		async for _ in websocket:
			pass
	finally:
		_websocket_replay_states.pop(websocket, None)
		_websocket_clients.discard(websocket)
		if history_cursor is not None:
			history_cursor.close()
		if history_connection is not None:
			history_connection.close()
	return websocket


async def broadcast_geojson(message, history_id=None):
	for websocket in tuple(_websocket_clients):
		if websocket.closed:
			_websocket_replay_states.pop(websocket, None)
			_websocket_clients.discard(websocket)
			continue
		replay_state = _websocket_replay_states.get(websocket)
		if replay_state is not None:
			if history_id is None or history_id > replay_state["through"]:
				replay_state["pending"].append((history_id, message))
			continue
		try:
			await websocket.send_str(message)
		except (ConnectionResetError, RuntimeError) as error:
			print(f"WebSocket client disconnected: {error}", flush=True)
			_websocket_replay_states.pop(websocket, None)
			_websocket_clients.discard(websocket)


def _send_geojson(geojson):
	if _websocket_loop is None:
		raise RuntimeError("WebSocket server is not running")
	message = json.dumps(geojson, allow_nan=False)
	is_fov_outline = any(
		feature.get("properties", {}).get("kind") == "fov-outline"
		for feature in geojson.get("features", [])
	)
	history_id = None
	if is_fov_outline:
		with _fov_outline_lock:
			_fov_outline_messages[geojson["beam_id"]] = message
	else:
		history_id = _websocket_history.append(message)
	future = asyncio.run_coroutine_threadsafe(
		broadcast_geojson(message, history_id),
		_websocket_loop,
	)
	future.result(timeout=5)


def _run_websocket_server(ready, startup_errors):
	global _websocket_loop
	loop = asyncio.new_event_loop()
	asyncio.set_event_loop(loop)
	app = web.Application()
	app.router.add_get("/", websocket_handler)
	runner = web.AppRunner(app)

	try:
		_websocket_history.initialize()
		loop.run_until_complete(runner.setup())
		site = web.TCPSite(runner, WEBHOST, WEBPORT)
		loop.run_until_complete(site.start())
	except Exception as error:
		startup_errors.append(error)
		ready.set()
		loop.run_until_complete(runner.cleanup())
		loop.close()
		return

	_websocket_loop = loop
	ready.set()
	loop.run_forever()
	loop.run_until_complete(runner.cleanup())
	loop.close()


def start_websocket_server():
	ready = threading.Event()
	startup_errors = []
	thread = threading.Thread(
		target=_run_websocket_server,
		args=(ready, startup_errors),
		name="maplibre-websocket",
		daemon=True,
	)
	thread.start()
	if not ready.wait(timeout=10):
		raise TimeoutError("WebSocket server did not start within 10 seconds")
	if startup_errors:
		raise RuntimeError(f"Could not start WebSocket server: {startup_errors[0]}") from startup_errors[0]
	print(f"WebSocket server listening on ws://{WEBHOST}:{WEBPORT}", flush=True)


def get_color(val, scale, cmap):
	if val < scale[0]:
		return to_rgba(cmap[0])
	elif val > scale[1]:
		return to_rgba(cmap[-1])
	else:
		index = min(
			int((val - scale[0]) / (scale[1] - scale[0]) * len(cmap)),
			len(cmap) - 1,
		)
		return to_rgba(cmap[index])


def _ring_area(ring):
	return sum(
		ring[index][0] * ring[(index + 1) % len(ring)][1]
		- ring[(index + 1) % len(ring)][0] * ring[index][1]
		for index in range(len(ring))
	)


def _clip_ring_at_longitude(ring, boundary, keep_greater):
	clipped = []

	def inside(point):
		return point[0] >= boundary if keep_greater else point[0] <= boundary

	def intersection(start, end):
		fraction = (boundary - start[0]) / (end[0] - start[0])
		return [
			boundary,
			start[1] + fraction * (end[1] - start[1]),
		]

	def append(point):
		if not clipped or not np.allclose(clipped[-1], point):
			clipped.append(point)

	previous = ring[-1]
	previous_inside = inside(previous)
	for current in ring:
		current_inside = inside(current)
		if current_inside:
			if not previous_inside:
				append(intersection(previous, current))
			append(current)
		elif previous_inside:
			append(intersection(previous, current))
		previous = current
		previous_inside = current_inside

	if len(clipped) > 1 and np.allclose(clipped[0], clipped[-1]):
		clipped.pop()
	return clipped


def _local_distance_km(lat1, lon1, lat2, lon2):
	mean_latitude = np.deg2rad((lat1 + lat2) / 2.0)
	delta_latitude = np.deg2rad(lat2 - lat1)
	delta_longitude = np.deg2rad(lon2 - lon1)
	return EARTH_RADIUS_KM * np.hypot(
		delta_latitude,
		np.cos(mean_latitude) * delta_longitude,
	)


def _great_circle_distance_km(lat1, lon1, lat2, lon2):
	lat1, lat2 = np.deg2rad([lat1, lat2])
	delta_latitude = lat2 - lat1
	delta_longitude = np.deg2rad(lon2 - lon1)
	haversine = (
		np.sin(delta_latitude / 2.0) ** 2
		+ np.cos(lat1) * np.cos(lat2) * np.sin(delta_longitude / 2.0) ** 2
	)
	haversine = np.clip(haversine, 0.0, 1.0)
	return 2.0 * EARTH_RADIUS_KM * np.arctan2(
		np.sqrt(haversine),
		np.sqrt(1.0 - haversine),
	)


def _adjust_cell_longitudes(cell_latitudes, cell_longitudes):
	best_longitudes = None
	best_local_diameter = float("inf")
	for reference_longitude in cell_longitudes:
		candidate = reference_longitude + (
			(cell_longitudes - reference_longitude + 180.0) % 360.0
		) - 180.0
		diameter = max(
			_local_distance_km(
				cell_latitudes[first],
				candidate[first],
				cell_latitudes[second],
				candidate[second],
			)
			for first in range(len(candidate))
			for second in range(first + 1, len(candidate))
		)
		if diameter < best_local_diameter:
			best_longitudes = candidate
			best_local_diameter = diameter
	diameter = max(
		_great_circle_distance_km(
			cell_latitudes[first],
			best_longitudes[first],
			cell_latitudes[second],
			best_longitudes[second],
		)
		for first in range(len(best_longitudes))
		for second in range(first + 1, len(best_longitudes))
	)
	return best_longitudes, diameter


def _cell_geometry(cell_latitudes, cell_longitudes):
	radians = np.deg2rad(cell_longitudes)
	center_longitude = np.rad2deg(np.arctan2(np.sin(radians).mean(), np.cos(radians).mean()))
	unwrapped_longitudes = center_longitude + (
		(cell_longitudes - center_longitude + 180.0) % 360.0
	) - 180.0
	center_latitude = cell_latitudes.mean()
	corner_order = np.argsort(np.arctan2(
		cell_latitudes - center_latitude,
		unwrapped_longitudes - center_longitude,
	))
	ring = [
		[float(unwrapped_longitudes[index]), float(cell_latitudes[index])]
		for index in corner_order
	]
	if _ring_area(ring) < 0:
		ring.reverse()

	first_zone = int(np.floor((min(point[0] for point in ring) + 180.0) / 360.0))
	last_zone = int(np.floor((max(point[0] for point in ring) + 180.0) / 360.0))
	polygons = []
	for zone in range(first_zone, last_zone + 1):
		left = -180.0 + 360.0 * zone
		right = 180.0 + 360.0 * zone
		clipped = _clip_ring_at_longitude(ring, left, keep_greater=True)
		clipped = _clip_ring_at_longitude(clipped, right, keep_greater=False)
		if len(clipped) < 3 or abs(_ring_area(clipped)) < 1e-12:
			continue

		shifted = [[longitude - 360.0 * zone, latitude] for longitude, latitude in clipped]
		if _ring_area(shifted) < 0:
			shifted.reverse()
		shifted.append(shifted[0].copy())
		polygons.append([shifted])

	if not polygons:
		raise ValueError("cell corners do not form a valid polygon")
	if len(polygons) == 1:
		return {"type": "Polygon", "coordinates": polygons[0]}
	return {"type": "MultiPolygon", "coordinates": polygons}


def transmit_data_to_socket(
	pkt_time,
	data,
	s_range,
	lats,
	lons,
	cmap,
	scale,
	beam,
	beam_id,
	station_name,
	frequency,
	rsep,
	frang,
	nrang,
	noise_search,
	noise_sky,
	nave,
	socket_id,
):
	"""Send radar metadata and per-cell velocity, power, spectral width, and range."""
	if len(data) != 3 or len(cmap) != 2 or len(scale) != 2:
		raise ValueError(
			"data must contain velocity, power, and spectral width; "
			"colormaps and scales must contain velocity and power"
		)
	values_by_product = [
		np.asarray(product_data, dtype=float).reshape(-1)
		for product_data in data
	]
	ranges = np.asarray(s_range, dtype=float).reshape(-1)
	product_scales = [list(product_scale) for product_scale in scale]
	latitudes = np.asarray(lats, dtype=float)
	longitudes = np.asarray(lons, dtype=float)

	if latitudes.shape != longitudes.shape:
		raise ValueError("latitude and longitude corner arrays must have matching shapes")
	if latitudes.ndim == 1 and latitudes.size == 4:
		latitudes = latitudes.reshape(1, 4)
		longitudes = longitudes.reshape(1, 4)
	elif latitudes.ndim >= 2 and latitudes.shape[-1] == 4:
		latitudes = latitudes.reshape(-1, 4)
		longitudes = longitudes.reshape(-1, 4)
	else:
		raise ValueError("each cell must have four latitude and longitude corners")
	if any(values.size != latitudes.shape[0] for values in values_by_product):
		raise ValueError("each data array must contain one value for each coordinate cell")
	if ranges.size != latitudes.shape[0]:
		raise ValueError("s_range must contain one value for each coordinate cell")
	if any(
		len(product_scale) != 2 or product_scale[0] >= product_scale[1]
		for product_scale in product_scales
	):
		raise ValueError("each product scale must contain an increasing minimum and maximum")
	if not (
		all(np.isfinite(values).all() for values in values_by_product)
		and np.isfinite(ranges).all()
		and np.isfinite(latitudes).all()
		and np.isfinite(longitudes).all()
	):
		raise ValueError("data, slant ranges, and coordinates must contain only finite numbers")

	features = []
	wrap_debug_logged = False
	for cell_index, (cell_latitudes, cell_longitudes) in enumerate(
		zip(latitudes, longitudes)
	):
		adjusted_longitudes, diameter = _adjust_cell_longitudes(
			cell_latitudes,
			cell_longitudes,
		)
		if diameter > MAX_CELL_DIAMETER_KM:
			print(
				f"[geometry-skip] beam_id={beam_id}, beam={beam}, cell={cell_index}, "
				f"max_corner_distance_km={diameter:.1f}, "
				f"input_lats={cell_latitudes.tolist()}, "
				f"input_lons={cell_longitudes.tolist()}, "
				f"adjusted_lons={adjusted_longitudes.tolist()}",
				flush=True,
			)
			continue
		if not wrap_debug_logged and not np.allclose(
			adjusted_longitudes,
			cell_longitudes,
		):
			print(
				f"[geometry-wrap] beam_id={beam_id}, beam={beam}, cell={cell_index}, "
				f"input_lons={cell_longitudes.tolist()}, "
				f"adjusted_lons={adjusted_longitudes.tolist()}, "
				f"max_corner_distance_km={diameter:.1f}",
				flush=True,
			)
			wrap_debug_logged = True

		geometry = _cell_geometry(cell_latitudes, adjusted_longitudes)
		cell_values = [values[cell_index] for values in values_by_product]
		colors = []
		for value, product_scale, product_cmap in zip(
			cell_values[:2],
			product_scales,
			cmap,
		):
			red, green, blue, alpha = get_color(value, product_scale, product_cmap)
			colors.append(
				f"rgba({round(red * 255)}, {round(green * 255)}, "
				f"{round(blue * 255)}, {alpha:.3f})"
			)
		features.append({
			"type": "Feature",
			"geometry": geometry,
			"properties": {
				"kind": "radar-cell",
				"value": float(cell_values[0]),
				"velocity": float(cell_values[0]),
				"power": float(cell_values[1]),
				"w_l": float(cell_values[2]),
				"s_range": float(ranges[cell_index]),
				"velocity_color": colors[0],
				"power_color": colors[1],
				"color": colors[0],
				"beam": int(beam),
				"beam_id": beam_id,
			},
		})

	geojson = {
		"type": "FeatureCollection",
		"time": pkt_time.isoformat(),
		"beam": int(beam),
		"beam_id": beam_id,
		"station_name": station_name,
		"frequency": frequency,
		"rsep": rsep,
		"frang": frang,
		"nrang": nrang,
		"noise": noise_search,
		"noise.search": noise_search,
		"noise.skynoise": noise_sky,
		"nave": nave,
		"socket_id": socket_id,
		"v_cmap": cmap[0],
		"p_cmap": cmap[1],
		"features": features,
	}
	_send_geojson(geojson)
	return geojson


def get_cell_corners(lats, lons, beam, slist):
	latitudes = np.asarray(lats)
	longitudes = np.asarray(lons)
	gates = np.asarray(slist)

	if latitudes.ndim != 2 or latitudes.shape != longitudes.shape:
		raise ValueError("latitude and longitude FOV grids must have matching 2D shapes")
	if gates.size and not np.issubdtype(gates.dtype, np.integer):
		raise ValueError("range gates must be integers")
	gates = gates.astype(np.intp, copy=False).reshape(-1)
	if beam < 0 or beam + 1 >= latitudes.shape[0]:
		raise ValueError(f"beam index {beam} is outside the FOV grid")
	if np.any(gates < 0) or np.any(gates + 1 >= latitudes.shape[1]):
		raise ValueError("a range gate is outside the FOV grid")

	return (
		np.column_stack((
			latitudes[beam, gates],
			latitudes[beam + 1, gates],
			latitudes[beam + 1, gates + 1],
			latitudes[beam, gates + 1],
		)),
		np.column_stack((
			longitudes[beam, gates],
			longitudes[beam + 1, gates],
			longitudes[beam + 1, gates + 1],
			longitudes[beam, gates + 1],
		)),
	)


def _outline_line_geometry(coordinates):
	unwrapped = [coordinates[0].copy()]
	for longitude, latitude in coordinates[1:]:
		previous_longitude = unwrapped[-1][0]
		adjusted_longitude = previous_longitude + (
			(longitude - previous_longitude + 180.0) % 360.0
		) - 180.0
		unwrapped.append([float(adjusted_longitude), float(latitude)])

	lines = []
	first_zone = int(np.floor((unwrapped[0][0] + 180.0) / 360.0))
	current = [[unwrapped[0][0] - 360.0 * first_zone, unwrapped[0][1]]]
	for start, end in zip(unwrapped, unwrapped[1:]):
		start_zone = int(np.floor((start[0] + 180.0) / 360.0))
		end_zone = int(np.floor((end[0] + 180.0) / 360.0))
		if start_zone == end_zone:
			current.append([end[0] - 360.0 * start_zone, end[1]])
			continue

		direction = 1 if end[0] > start[0] else -1
		boundary = (180.0 if direction > 0 else -180.0) + 360.0 * start_zone
		fraction = (boundary - start[0]) / (end[0] - start[0])
		intersection_latitude = start[1] + fraction * (end[1] - start[1])
		current.append([
			boundary - 360.0 * start_zone,
			intersection_latitude,
		])
		if len(current) > 1:
			lines.append(current)

		next_zone = start_zone + direction
		current = [
			[boundary - 360.0 * next_zone, intersection_latitude],
			[end[0] - 360.0 * next_zone, end[1]],
		]

	if len(current) > 1:
		lines.append(current)
	if len(lines) == 1:
		return {"type": "LineString", "coordinates": lines[0]}
	return {"type": "MultiLineString", "coordinates": lines}


def fov_outline_geojson(lats, lons, beam_id=None):
	latitudes = np.asarray(lats, dtype=float)
	longitudes = np.asarray(lons, dtype=float)
	if (
		latitudes.ndim != 2
		or latitudes.shape != longitudes.shape
		or min(latitudes.shape) < 2
	):
		raise ValueError("latitude and longitude FOV grids must be matching 2D grids")
	if not np.isfinite(latitudes).all() or not np.isfinite(longitudes).all():
		raise ValueError("latitude and longitude FOV grids must contain only finite numbers")

	outline = np.concatenate((
		np.column_stack((longitudes[0, :], latitudes[0, :])),
		np.column_stack((longitudes[1:, -1], latitudes[1:, -1])),
		np.column_stack((longitudes[-1, -2::-1], latitudes[-1, -2::-1])),
		np.column_stack((longitudes[-2:0:-1, 0], latitudes[-2:0:-1, 0])),
	))
	outline = np.vstack((outline, outline[0]))
	geojson = {
		"type": "FeatureCollection",
		"features": [{
			"type": "Feature",
			"properties": {"kind": "fov-outline"},
			"geometry": _outline_line_geometry(outline.tolist()),
		}],
	}
	if beam_id is not None:
		geojson["beam_id"] = beam_id
	return geojson


HOST = ["127.0.0.1","127.0.0.1"]
PORT = [7043, 7044]
MAX_JSON_LINE_LENGTH = 1_000_000

radars = pydarn.SuperDARNRadars.radars
if not isinstance(next(iter(radars)), int):
    radars = {k.value: v for k, v in radars.items()}
	
smsep_l=[0 for _ in range(len(radars))]
nrang_l=[0 for _ in range(len(radars))]
lagfr_l=[0 for _ in range(len(radars))]
rxrise_l=[0 for _ in range(len(radars))]
fov_lats = [None for _ in range(len(radars))]
fov_lons = [None for _ in range(len(radars))]
s_range = [None for _ in range(len(radars))]

def process_packet(packet, host, port):
	if not isinstance(packet, dict):
		raise ValueError("radar packet must be an object")
	pkt_time = dt.datetime(
		packet["time.yr"],
		packet["time.mo"],
		packet["time.dy"],
		packet["time.hr"],
		packet["time.mt"],
		packet["time.sc"],
	)
	nrang = packet["nrang"]
	lagfr = packet["lagfr"]
	rxrise = packet["rxrise"]
	smsep = packet["smsep"]
	beam = int(packet["bmnum"])
	station_id = int(packet["stid"])
	slist = packet.get("slist")
	if not 0 <= beam <= 63:
		raise ValueError(f"beam number {beam} is outside the supported range")
	if station_id not in radars:
		raise ValueError(f"unknown radar station ID {station_id}")
	if (
		not isinstance(nrang, int)
		or isinstance(nrang, bool)
		or not 1 <= nrang <= 1024
	):
		raise ValueError(f"range count {nrang!r} is outside the supported range")
	if not isinstance(slist, list) or len(slist) > 1024:
		raise ValueError("range gate list is missing or exceeds the supported size")
	if any(
		not isinstance(gate, int) or isinstance(gate, bool) or not 0 <= gate < nrang
		for gate in slist
	):
		raise ValueError("range gate list contains an invalid gate")
	for field in ("tfreq", "rsep", "frang", "noise.search", "noise.sky", "nave"):
		value = packet[field]
		if (
			isinstance(value, bool)
			or not isinstance(value, (int, float))
			or not np.isfinite(value)
		):
			raise ValueError(f"radar field {field!r} must be a finite number")
	if packet["tfreq"] < 0 or packet["rsep"] <= 0 or packet["frang"] < 0:
		raise ValueError("frequency and range metadata are outside the supported range")

	sta_info = radars[station_id]

	if (
		fov_lats[station_id] is None
		or smsep_l[station_id] != smsep
		or nrang_l[station_id] != nrang
		or lagfr_l[station_id] != lagfr
		or rxrise_l[station_id] != rxrise
	):
		smsep_l[station_id] = smsep
		nrang_l[station_id] = nrang
		lagfr_l[station_id] = lagfr
		rxrise_l[station_id] = rxrise
		fov_lats[station_id], fov_lons[station_id], s_range[station_id] = radarFov(
			sta_info.hardware_info,
			lagfr,
			rxrise,
			smsep,
			nrang,
		)
		_send_geojson(fov_outline_geojson(
			fov_lats[station_id],
			fov_lons[station_id],
			f"{host}:{port}:{station_id}:outline",
		))

	cell_lats, cell_lons = get_cell_corners(
		fov_lats[station_id],
		fov_lons[station_id],
		beam,
		slist,
	)

	print(f"[{dt.datetime.now()}] {pkt_time}: STID: {station_id}, beam: {beam}", flush=True)
	#print(f"Slists: {slist}", flush=True)
	#print(f"Lat cell corners: {cell_lats}", flush=True)
	#print(f"Lon cell corners: {cell_lons}", flush=True)
	#print(f"SRang: {srang[slist]}", flush=True)

	beam_id = f"{host}:{port}:{station_id}:{beam}"
	transmit_data_to_socket(
		pkt_time,
		[packet["v"], packet["p_l"], packet["w_l"]],
		np.asarray(s_range[station_id], dtype=float).reshape(-1)[slist],
		cell_lats,
		cell_lons,
		[v_cmap, p_cmap],
		[vscale, pscale],
		beam,
		beam_id,
		sta_info.name,
		packet["tfreq"],
		packet["rsep"],
		packet["frang"],
		packet["nrang"],
		packet["noise.search"],
		packet["noise.sky"],
		packet["nave"],
		f"{host}:{port}",
	)


def read_source(host, port):
	while True:
		try:
			with socket.create_connection((host, port)) as client:
				print(f"Connected to JSON stream at {host}:{port}", flush=True)
				with client.makefile("r", encoding="utf-8") as stream:
					while line := stream.readline(MAX_JSON_LINE_LENGTH + 1):
						if len(line) > MAX_JSON_LINE_LENGTH:
							print(
								f"Ignoring oversized JSON packet from {host}:{port}; "
								"reconnecting",
								flush=True,
							)
							break
						try:
							packet = json.loads(line)
							if not isinstance(packet, dict):
								print(f"Ignoring non-object JSON from {host}:{port}", flush=True)
								continue
							process_packet(packet, host, port)
						except json.JSONDecodeError as error:
							print(f"Ignoring invalid JSON from {host}:{port}: {error}", flush=True)
						except KeyError as error:
							print(f"Missing key from {host}:{port}: {error}", flush=True)
						except (IndexError, TypeError, ValueError) as error:
							print(f"Invalid packet from {host}:{port}: {error}", flush=True)
				print(f"Connection to {host}:{port} closed; reconnecting...", flush=True)
		except OSError as error:
			print(f"Connection to {host}:{port} failed: {error}; retrying in 5 seconds", flush=True)
		time.sleep(5)


def main():
	if not HOST or len(HOST) != len(PORT):
		raise ValueError("HOST and PORT must be non-empty arrays of equal length")

	start_websocket_server()
	threads = [
		threading.Thread(
			target=read_source,
			args=(host, port),
			name=f"socket-reader-{index}",
			daemon=True,
		)
		for index, (host, port) in enumerate(zip(HOST, PORT))
	]
	for thread in threads:
		thread.start()
	try:
		for thread in threads:
			thread.join()
	except KeyboardInterrupt:
		print("\nStopped reading.", flush=True)


if __name__ == "__main__":
	main()
