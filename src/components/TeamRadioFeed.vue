<script setup>
import { ref, computed, watch, onUnmounted } from "vue";
import { getLiveRadioAudioUrl } from "../api.js";
import { formatTimeInZone, getLocalTimezoneLabel } from "../utils.js";
import F1Icon from "./F1Icon.vue";
import PitwallSelect from "./PitwallSelect.vue";

const props = defineProps({
  clips: { type: Array, default: () => [] },
  paused: { type: Boolean, default: false },
  timeMode: { type: String, default: "local" },
  gmtOffset: { type: String, default: "" },
  zoneLabel: { type: String, default: "" },
});

const selectedDriver = ref("all");
const autoPlay = ref(false);
const activeClipId = ref(null);
const playState = ref("idle"); // "idle" | "loading" | "playing" | "paused" | "error"
const audioRef = ref(null);

let initializedSeen = false;
const seenClipIds = new Set();
const autoQueue = [];

const zoneBadgeLabel = computed(
  () => props.zoneLabel || getLocalTimezoneLabel(),
);

const matchesFilter = (clip) =>
  selectedDriver.value === "all" ||
  String(clip?.driver_number) === String(selectedDriver.value);

const driverOptions = computed(() => {
  const counts = new Map();
  for (const clip of props.clips) {
    const num = String(clip?.driver_number || "");
    if (!num) continue;
    const entry = counts.get(num);
    if (entry) {
      entry.count += 1;
    } else {
      counts.set(num, {
        driver_number: num,
        abbreviation: clip.abbreviation || num,
        full_name: clip.full_name || clip.abbreviation || num,
        team_name: clip.team_name || "",
        team_color: clip.team_color || "777777",
        count: 1,
      });
    }
  }
  const drivers = [...counts.values()].sort((a, b) =>
    a.abbreviation.localeCompare(b.abbreviation),
  );
  return [
    {
      value: "all",
      label: "All Drivers",
      triggerLabel: "All Drivers",
      meta: String(props.clips.length),
      metaMono: true,
    },
    ...drivers.map((d) => ({
      value: d.driver_number,
      label: `${d.abbreviation} — ${d.full_name}`,
      triggerLabel: d.abbreviation,
      color: `#${d.team_color}`,
      meta: String(d.count),
      metaMono: true,
      searchText: `${d.driver_number} ${d.team_name}`,
    })),
  ];
});

watch(driverOptions, (opts) => {
  if (
    selectedDriver.value !== "all" &&
    !opts.some((o) => String(o.value) === String(selectedDriver.value))
  ) {
    selectedDriver.value = "all";
  }
});

const filteredClips = computed(() =>
  selectedDriver.value === "all"
    ? props.clips
    : props.clips.filter(matchesFilter),
);

const formatTime = (utcStr) =>
  formatTimeInZone(utcStr, {
    mode: props.timeMode,
    gmtOffset: props.gmtOffset,
    includeSeconds: true,
  });

function stopAudio() {
  autoQueue.length = 0;
  activeClipId.value = null;
  playState.value = "idle";
  const el = audioRef.value;
  if (el) {
    el.pause();
    el.removeAttribute("src");
    el.load();
  }
}

function playNextQueued() {
  if (!autoPlay.value || props.paused) {
    autoQueue.length = 0;
    return;
  }
  while (autoQueue.length) {
    const next = autoQueue.shift();
    if (matchesFilter(next)) {
      playClip(next, true);
      return;
    }
  }
}

function startPlay(el, clipId, advanceOnFail = false) {
  playState.value = "loading";
  el.play().catch((err) => {
    if (activeClipId.value === clipId && err?.name !== "AbortError") {
      playState.value = "error";
      if (advanceOnFail) playNextQueued();
    }
  });
}

function playClip(clip, fromAuto = false) {
  const url = getLiveRadioAudioUrl(clip?.audio_path);
  const el = audioRef.value;
  if (!url || !el) return;
  if (!fromAuto) autoQueue.length = 0;

  if (
    activeClipId.value === clip.id &&
    playState.value !== "error" &&
    el.getAttribute("src")
  ) {
    if (!el.paused) el.pause();
    else startPlay(el, clip.id);
    return;
  }

  activeClipId.value = clip.id;
  el.src = url;
  startPlay(el, clip.id, true);
}

const onAudioPause = () => {
  if (activeClipId.value && playState.value === "playing")
    playState.value = "paused";
};

const onAudioEnded = () => {
  playState.value = "idle";
  playNextQueued();
};

const onAudioError = () => {
  if (!activeClipId.value) return;
  playState.value = "error";
  playNextQueued();
};

const toggleAutoPlay = () => {
  autoPlay.value = !autoPlay.value;
  autoQueue.length = 0;
};

watch(
  () => props.paused,
  (isPaused) => {
    if (isPaused) stopAudio();
  },
);

watch(
  () => props.clips,
  (list) => {
    const items = Array.isArray(list) ? list : [];
    if (!initializedSeen) {
      for (const c of items) {
        if (c?.id) seenClipIds.add(c.id);
      }
      initializedSeen = true;
      return;
    }

    const fresh = [];
    for (const c of items) {
      if (c?.id && !seenClipIds.has(c.id)) {
        seenClipIds.add(c.id);
        fresh.push(c);
      }
    }

    if (autoPlay.value && !props.paused && fresh.length) {
      for (const clip of fresh.reverse()) {
        if (matchesFilter(clip)) autoQueue.push(clip);
      }
      if (playState.value !== "playing" && playState.value !== "loading") {
        playNextQueued();
      }
    }
  },
  { immediate: true },
);

onUnmounted(stopAudio);
</script>

<template>
  <aside class="tr-card" aria-label="Live Driver Radio">
    <audio
      ref="audioRef"
      preload="none"
      @playing="playState = 'playing'"
      @waiting="playState = 'loading'"
      @pause="onAudioPause"
      @ended="onAudioEnded"
      @error="onAudioError"
    />

    <div class="tr-header">
      <div class="tr-title-group">
        <F1Icon name="radio" :size="15" class="tr-header-icon" />
        <h3 class="tr-title">Team Radio</h3>
        <span v-if="clips.length" class="tr-count-badge mono">
          {{ clips.length }}
        </span>
      </div>

      <div class="tr-header-actions">
        <span
          class="tr-tz-badge mono"
          :title="`Timestamps shown in ${zoneBadgeLabel}`"
        >
          {{ zoneBadgeLabel }}
        </span>
        <button
          type="button"
          class="auto-chip"
          :class="{ active: autoPlay }"
          :aria-pressed="autoPlay"
          title="Automatically play incoming radio clips"
          @click="toggleAutoPlay"
        >
          Auto
        </button>
      </div>
    </div>

    <div v-if="clips.length" class="tr-toolbar">
      <PitwallSelect
        v-model="selectedDriver"
        :options="driverOptions"
        placeholder="All Drivers"
        search-placeholder="Filter driver..."
      />
    </div>

    <div v-if="!filteredClips.length" class="tr-empty">
      <p class="tr-empty-title">
        {{
          clips.length
            ? "No radio clips for this driver"
            : "No driver radio clips yet"
        }}
      </p>
      <p class="tr-empty-sub">
        {{
          clips.length
            ? "Switch to All Drivers to hear radio across the grid."
            : "Broadcast team radio clips appear here live during the session."
        }}
      </p>
      <button
        v-if="clips.length && selectedDriver !== 'all'"
        type="button"
        class="tr-reset-btn"
        @click="selectedDriver = 'all'"
      >
        Show all drivers
      </button>
    </div>

    <ul v-else class="tr-list">
      <li
        v-for="clip in filteredClips"
        :key="clip.id"
        class="tr-item"
        :class="{ 'is-active': activeClipId === clip.id }"
      >
        <div class="tr-row">
          <button
            type="button"
            class="play-btn"
            :class="{
              playing: activeClipId === clip.id && playState === 'playing',
            }"
            :aria-label="`${
              activeClipId === clip.id && playState === 'playing'
                ? 'Pause'
                : 'Play'
            } ${clip.full_name} radio at ${formatTime(clip.utc)}`"
            @click="playClip(clip)"
          >
            <span
              v-if="activeClipId === clip.id && playState === 'loading'"
              class="btn-spinner"
              aria-hidden="true"
            ></span>
            <F1Icon
              v-else-if="activeClipId === clip.id && playState === 'playing'"
              name="pause"
              :size="12"
            />
            <F1Icon v-else name="play" :size="12" />
          </button>

          <div class="tr-info">
            <div class="tr-meta-top">
              <span
                class="team-dot"
                :style="{
                  backgroundColor: '#' + (clip.team_color || '777777'),
                }"
              ></span>
              <span class="drv-tla">{{ clip.abbreviation }}</span>
              <span v-if="clip.driver_number" class="drv-num mono">
                #{{ clip.driver_number }}
              </span>
              <span class="tr-time mono">{{ formatTime(clip.utc) }}</span>
            </div>
            <span class="team-label">{{
              clip.team_name || clip.full_name
            }}</span>
          </div>
        </div>

        <p
          v-if="activeClipId === clip.id && playState === 'error'"
          class="tr-error-text"
          role="status"
        >
          Clip unavailable — tap play to retry.
        </p>
      </li>
    </ul>
  </aside>
</template>

<style scoped>
.tr-card {
  background: var(--card-bg-color);
  border: 1px solid var(--border-color);
  border-radius: 10px;
  display: flex;
  flex-direction: column;
  height: 100%;
}

.tr-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.5rem;
  padding: 0.7rem 0.9rem;
  min-height: 50px;
  border-bottom: 1px solid var(--border-color);
  border-radius: 9px 9px 0 0;
  background: var(--item-bg-color);
  flex-wrap: wrap;
}

.tr-title-group,
.tr-header-actions {
  display: inline-flex;
  align-items: center;
  gap: 0.4rem;
}

.tr-header-icon {
  color: var(--primary-color);
}

.tr-title {
  margin: 0;
  font-size: 0.92rem;
  font-weight: 800;
  text-transform: uppercase;
  letter-spacing: 0.8px;
}

.tr-count-badge,
.tr-tz-badge {
  font-size: 0.68rem;
  font-weight: 700;
  padding: 0.1rem 0.4rem;
  border-radius: 4px;
  border: 1px solid var(--border-color);
  background: var(--card-bg-color);
  color: var(--muted-text-color);
}

.tr-count-badge {
  border-radius: 999px;
  color: var(--text-color);
}

.auto-chip {
  border: 1px solid var(--border-color);
  background: var(--card-bg-color);
  color: var(--muted-text-color);
  font-size: 0.7rem;
  font-weight: 700;
  padding: 0.2rem 0.52rem;
  border-radius: 999px;
  cursor: pointer;
  transition:
    color 0.15s ease,
    border-color 0.15s ease,
    background-color 0.15s ease;
}

.auto-chip:hover {
  color: var(--text-color);
  border-color: var(--primary-color);
}

.auto-chip.active {
  background: var(--accent-color);
  color: #b91c1c;
  border-color: var(--primary-color);
}

html[data-theme="dark"] .auto-chip.active {
  color: #fca5a5;
}

.tr-toolbar {
  padding: 0.45rem 0.7rem;
  border-bottom: 1px solid var(--border-color);
}

.tr-toolbar :deep(.pw-trigger) {
  padding: 0.42rem 0.7rem;
  font-size: 0.8rem;
  border-radius: 6px;
}

.tr-empty {
  padding: 1.5rem 1.1rem;
  text-align: center;
  color: var(--muted-text-color);
  font-size: 0.84rem;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 0.35rem;
}

.tr-empty-title {
  margin: 0;
  font-weight: 700;
  color: var(--text-color);
}

.tr-empty-sub {
  margin: 0;
  font-size: 0.78rem;
  max-width: 32ch;
}

.tr-reset-btn {
  margin-top: 0.25rem;
  border: 1px solid var(--border-color);
  background: var(--item-bg-color);
  color: var(--text-color);
  font-size: 0.75rem;
  font-weight: 700;
  padding: 0.3rem 0.68rem;
  border-radius: 6px;
  cursor: pointer;
}

.tr-reset-btn:hover {
  border-color: var(--primary-color);
}

.tr-list {
  list-style: none;
  margin: 0;
  padding: 0;
  flex: 1 1 0;
  min-height: 0;
  overflow-y: auto;
  border-radius: 0 0 9px 9px;
}

.tr-item {
  padding: 0.55rem 0.8rem;
  border-bottom: 1px solid var(--border-color);
  display: flex;
  flex-direction: column;
  gap: 0.3rem;
}

.tr-item:last-child {
  border-bottom: none;
}

.tr-item.is-active {
  background: var(--accent-color);
}

.tr-row {
  display: flex;
  align-items: center;
  gap: 0.6rem;
  min-width: 0;
}

.play-btn {
  width: 30px;
  height: 30px;
  border-radius: 50%;
  border: 1px solid var(--border-color);
  background: var(--item-bg-color);
  color: var(--text-color);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  flex-shrink: 0;
  padding: 0;
  transition:
    background-color 0.15s ease,
    border-color 0.15s ease,
    color 0.15s ease;
}

.play-btn:hover {
  border-color: var(--primary-color);
  color: var(--primary-color);
}

.play-btn.playing {
  background: var(--primary-color);
  border-color: var(--primary-color);
  color: #ffffff;
}

.btn-spinner {
  width: 12px;
  height: 12px;
  border: 2px solid var(--border-color);
  border-top-color: var(--primary-color);
  border-radius: 50%;
  animation: spin 0.75s linear infinite;
}

.tr-info {
  display: flex;
  flex-direction: column;
  gap: 0.1rem;
  flex: 1 1 auto;
  min-width: 0;
}

.tr-meta-top {
  display: flex;
  align-items: center;
  gap: 0.35rem;
  min-width: 0;
}

.team-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  flex-shrink: 0;
}

.drv-tla {
  font-size: 0.82rem;
  font-weight: 800;
  color: var(--text-color);
}

.drv-num,
.tr-time {
  font-size: 0.71rem;
  color: var(--muted-text-color);
}

.tr-time {
  margin-left: auto;
}

.team-label {
  font-size: 0.73rem;
  color: var(--muted-text-color);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.tr-error-text {
  margin: 0;
  font-size: 0.73rem;
  font-weight: 600;
  color: #b91c1c;
}

html[data-theme="dark"] .tr-error-text {
  color: #fca5a5;
}

@media (max-width: 1280px) {
  .tr-card {
    height: auto;
  }

  .tr-list {
    flex: initial;
    max-height: 320px;
  }
}

@media (max-width: 768px) {
  .tr-header {
    padding: 0.6rem 0.75rem;
  }

  .tr-list {
    max-height: 260px;
  }

  .play-btn {
    width: 32px;
    height: 32px;
  }
}
</style>
