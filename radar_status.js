(function (global) {
  const staleAfterMs = 5 * 60 * 1000;
  const livePacketWindowMs = 20 * 1000;
  const futurePacketToleranceMs = 5 * 60 * 1000;
  const matchers = {
    kingsalmon: name => name.includes('king'),
    kodiak: name => name.includes('kodiak'),
    southpole: name => name.includes('south') || name.includes('sps'),
    mcmurdo: name => name.includes('mcmurdo') || name.includes('mcm')
  };
  const tags = new Map(
    [...document.querySelectorAll('.hero-tags .tag[data-radar]')]
      .map(tag => [tag.dataset.radar, tag])
  );
  const countElement = document.querySelector('[data-radar-count]');
  const lastPacketAt = new Map(Object.keys(matchers).map(key => [key, 0]));

  const keyForStation = stationName => {
    if (typeof stationName !== 'string') return null;
    const normalizedName = stationName.toLowerCase();
    return Object.entries(matchers)
      .find(([, matchesName]) => matchesName(normalizedName))?.[0] ?? null;
  };

  const refresh = () => {
    const now = Date.now();
    let activeCount = 0;
    for (const key of Object.keys(matchers)) {
      const lastSeen = lastPacketAt.get(key);
      const active = lastSeen > 0 && now - lastSeen <= staleAfterMs;
      if (active) activeCount += 1;

      const tag = tags.get(key);
      if (tag) {
        tag.classList.toggle('stale', !active);
        const radarName = tag.textContent.replace(/^●\s*/, '');
        tag.title = active
          ? `Recent packet received from ${radarName}`
          : `No packet received from ${radarName} in over five minutes`;
        tag.setAttribute(
          'aria-label',
          active ? `${radarName}: receiving data` : `${radarName}: no packet received in over five minutes`
        );
      }
    }

    if (countElement) {
      countElement.textContent = `${activeCount} ${activeCount === 1 ? 'radar' : 'radars'} online`;
    }
  };

  const markPacketReceived = stationName => {
    const key = keyForStation(stationName);
    if (!key) return;
    lastPacketAt.set(key, Date.now());
    refresh();
  };

  const isRecentPacket = packetTime => {
    if (typeof packetTime !== 'string') return false;
    const hasTimezone = /[Zz]|[+-]\d\d:?\d\d$/.test(packetTime);
    const timestamp = Date.parse(hasTimezone ? packetTime : `${packetTime}Z`);
    const age = Date.now() - timestamp;
    return Number.isFinite(timestamp) &&
      age >= -futurePacketToleranceMs &&
      age <= livePacketWindowMs;
  };

  const connectFeed = (websocketPort, sourcePorts) => {
    const wsProtocol = global.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const proxyPath = websocketPort === 8765
      ? global.RADAR_FEED1_PROXY_PATH
      : global.RADAR_FEED2_PROXY_PATH;
    const url = `${wsProtocol}//${global.location.host}${proxyPath}`;
    const websocket = new WebSocket(url);
    websocket.onmessage = ({ data }) => {
      const packet = global.RadarPayload.parse(data, sourcePorts);
      if (
        packet &&
        !packet.beam_id.endsWith(':outline') &&
        isRecentPacket(packet.time)
      ) {
        markPacketReceived(packet.station_name);
      }
    };
    websocket.onclose = () => window.setTimeout(
      () => connectFeed(websocketPort, sourcePorts),
      5000
    );
  };

  refresh();
  window.setInterval(refresh, 1000);

  if (document.body.hasAttribute('data-connect-radar-status')) {
    connectFeed(8765, [7043, 7044]);
    connectFeed(8766, [7045, 7046]);
  }

  global.RadarStatus = Object.freeze({ markPacketReceived });
})(window);
