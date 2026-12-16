(function (global) {
  const MAX_MESSAGE_LENGTH = 1_000_000;
  const MAX_FEATURES = 2_048;
  const MAX_COORDINATES = 65_536;
  const MAX_CMAP_COLORS = 256;
  const colorPattern = /^#(?:[\da-f]{3}|[\da-f]{4}|[\da-f]{6}|[\da-f]{8})$/i;
  const rgbaPattern = /^rgba\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(0(?:\.\d+)?|1(?:\.0+)?)\s*\)$/i;
  const coordinateDepth = {
    LineString: 1,
    MultiLineString: 2,
    Polygon: 2,
    MultiPolygon: 3
  };

  const isSafeColor = value => {
    if (typeof value !== 'string') return false;
    if (colorPattern.test(value)) return true;
    const match = rgbaPattern.exec(value);
    return match !== null &&
      match.slice(1, 4).every(channel => Number(channel) <= 255) &&
      Number(match[4]) <= 1;
  };

  const isValidColorMap = value =>
    Array.isArray(value) &&
    value.length > 0 &&
    value.length <= MAX_CMAP_COLORS &&
    value.every(color => typeof color === 'string' && colorPattern.test(color));

  const isValidPosition = position =>
    Array.isArray(position) &&
    (position.length === 2 || position.length === 3) &&
    Number.isFinite(position[0]) &&
    Number.isFinite(position[1]) &&
    Math.abs(position[0]) <= 360 &&
    Math.abs(position[1]) <= 90 &&
    (position.length === 2 || Number.isFinite(position[2]));

  const isValidCoordinates = (coordinates, depth, budget) => {
    if (depth === 0) {
      budget.count += 1;
      return budget.count <= MAX_COORDINATES && isValidPosition(coordinates);
    }
    return Array.isArray(coordinates) &&
      coordinates.length > 0 &&
      coordinates.every(coordinate => isValidCoordinates(coordinate, depth - 1, budget));
  };

  const isAllowedStation = (name, ports) => {
    if (typeof name !== 'string' || name.length === 0 || name.length > 80) return false;
    if (/[\u0000-\u001f\u007f]/.test(name)) return false;
    const normalized = name.toLowerCase();
    if (ports.some(port => port === 7043 || port === 7044)) {
      return normalized.includes('kodiak') || normalized.includes('king');
    }
    return normalized.includes('south') ||
      normalized.includes('sps') ||
      normalized.includes('mcmurdo') ||
      normalized.includes('mcm');
  };

  const parse = (data, allowedPorts) => {
    if (typeof data !== 'string' || data.length > MAX_MESSAGE_LENGTH) return null;

    let payload;
    try {
      payload = JSON.parse(data);
    } catch {
      return null;
    }
    if (!payload || payload.type !== 'FeatureCollection' || !Array.isArray(payload.features)) {
      return null;
    }
    if (payload.features.length > MAX_FEATURES) return null;

    if (typeof payload.beam_id !== 'string' || payload.beam_id.length > 64) return null;
    const beamIdMatch = /^127\.0\.0\.1:(\d{1,5}):(\d{1,5}):(outline|\d{1,2})$/.exec(payload.beam_id);
    if (!beamIdMatch) return null;
    const port = Number(beamIdMatch[1]);
    const stationId = Number(beamIdMatch[2]);
    if (!allowedPorts.includes(port) || stationId > 65_535) return null;

    const isOutline = beamIdMatch[3] === 'outline';
    const beam = Number(beamIdMatch[3]);
    if (!isOutline && (
      !Number.isInteger(payload.beam) ||
      payload.beam !== beam ||
      beam < 0 ||
      beam > 63 ||
      !isAllowedStation(payload.station_name, allowedPorts) ||
      !Number.isFinite(payload.frequency) ||
      !Number.isFinite(payload.noise)
    )) {
      return null;
    }

    for (const key of ['frequency', 'rsep', 'frang', 'nrang', 'noise', 'noise.search', 'noise.skynoise', 'nave']) {
      if (payload[key] !== undefined && !Number.isFinite(payload[key])) return null;
    }
    if (
      (!isOutline && (typeof payload.time !== 'string' || payload.time.length > 64)) ||
      (isOutline && payload.time !== undefined &&
        (typeof payload.time !== 'string' || payload.time.length > 64))
    ) {
      return null;
    }

    const coordinateBudget = { count: 0 };
    for (const feature of payload.features) {
      if (
        !feature ||
        feature.type !== 'Feature' ||
        !feature.properties ||
        Array.isArray(feature.properties) ||
        !feature.geometry ||
        Array.isArray(feature.geometry)
      ) {
        return null;
      }

      const { kind } = feature.properties;
      const geometryType = feature.geometry.type;
      if (
        (isOutline !== (kind === 'fov-outline')) ||
        (kind === 'radar-cell' && !['Polygon', 'MultiPolygon'].includes(geometryType)) ||
        (kind === 'fov-outline' && !['LineString', 'MultiLineString'].includes(geometryType)) ||
        (kind !== 'radar-cell' && kind !== 'fov-outline')
      ) {
        return null;
      }
      if (!isValidCoordinates(
        feature.geometry.coordinates,
        coordinateDepth[geometryType],
        coordinateBudget
      )) {
        return null;
      }

      for (const key of ['value', 'velocity', 'power', 'w_l', 's_range']) {
        const value = feature.properties[key];
        if (value !== undefined && !Number.isFinite(value)) return null;
      }
      if (
        feature.properties.s_range !== undefined &&
        (feature.properties.s_range < 0 || feature.properties.s_range > 5_000)
      ) {
        return null;
      }
      for (const key of ['color', 'velocity_color', 'power_color']) {
        if (feature.properties[key] !== undefined && !isSafeColor(feature.properties[key])) {
          feature.properties[key] = null;
        }
      }
    }

    if (payload.v_cmap !== undefined && !isValidColorMap(payload.v_cmap)) {
      payload.v_cmap = null;
    }
    if (payload.p_cmap !== undefined && !isValidColorMap(payload.p_cmap)) {
      payload.p_cmap = null;
    }
    payload.socket_id = `127.0.0.1:${port}`;
    return payload;
  };

  const setBounded = (map, key, value, limit) => {
    if (map.has(key)) map.delete(key);
    while (map.size >= limit) map.delete(map.keys().next().value);
    map.set(key, value);
  };

  global.RadarPayload = Object.freeze({
    isSafeColor,
    isValidColorMap,
    parse,
    setBounded
  });
})(window);
