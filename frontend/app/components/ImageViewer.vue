<script setup lang="ts">
// The pictures of one post, full screen: a row that is swiped or stepped through, with zoom.
// It is shown with v-if, so mounting opens it and unmounting removes everything it added.

// Field that marks the history entry of the open viewer, so that Back closes it.
const HISTORY_FIELD = 'alpheusViewer'
const ZOOM = 2
// A second tap or click this soon and this near to the first one zooms.
const DOUBLE_TAP_MS = 400
const DOUBLE_TAP_PIXELS = 30
// A pointer that moved further than this was dragged or swiped, not clicked.
const DRAG_PIXELS = 8
const SWIPE_CLOSE_PIXELS = 80
// The row has stopped when no scroll event came for this long.
const SETTLE_MS = 150

interface ViewerImage {
  key: string
  preview: string
  large: string
}

const props = defineProps<{
  images: ViewerImage[]
  start: number
  title: string
  time: string
  // Link to the original post, already passed through safeLink.
  original?: string
}>()
const emit = defineEmits<{
  close: []
  openOriginal: []
}>()

const dialog = ref<HTMLDialogElement | null>(null)
const track = ref<HTMLElement | null>(null)
const closeButton = ref<HTMLButtonElement | null>(null)

// The picture in view, read from the scroll position.
const index = ref(props.start)
// The picture asked for, so that two quick presses move two pictures while the row still
// scrolls.
const want = ref(props.start)
// Offset of the zoomed picture from the centre; null while it is not zoomed.
const zoom = ref<{ x: number, y: number } | null>(null)
const dragging = ref(false)
// The browser's own two-finger zoom is on: one finger then moves the page, not the viewer.
const pinched = ref(false)
// Keys of the pictures whose large version has arrived.
const loaded = ref(new Set<string>())

let settleTimer: ReturnType<typeof setTimeout> | undefined
let press: { id: number, x: number, y: number, panX: number, panY: number } | null = null
let moved = false
let lastTap: { time: number, x: number, y: number } | null = null
let touchStart: { x: number, y: number } | null = null
// True once the history entry is being left (or Back has left it already).
let leaving = false
let closed = false
let pageStyle = { overflow: '', scrollbarGutter: '' }

function pictureSource(image: ViewerImage): string {
  return loaded.value.has(image.key) ? image.large : image.preview
}

// Only the open picture and its neighbours fetch their large version.
function loadsLarge(image: ViewerImage, position: number): boolean {
  return (
    image.large !== image.preview
    && !loaded.value.has(image.key)
    && Math.abs(position - index.value) <= 1
  )
}

function markLoaded(key: string) {
  loaded.value = new Set([...loaded.value, key])
}

// --- Closing and the history entry ---------------------------------------------------------

function hasEntry(): boolean {
  return Boolean(window.history.state?.[HISTORY_FIELD])
}

function finish() {
  if (closed) return
  closed = true
  leaving = true
  emit('close')
}

// Returns false when there is no entry to remove.
function removeEntry(): boolean {
  if (leaving || !hasEntry()) return false
  leaving = true
  window.history.back()
  return true
}

// Every way of closing except Back: the entry is removed first, and the popstate that
// follows closes the viewer. Calling it again meanwhile does nothing.
function close() {
  if (!leaving && !removeEntry()) finish()
}

function onPopstate() {
  if (!hasEntry()) finish()
}

// --- Moving between pictures ---------------------------------------------------------------

function scrollToWanted(behavior: ScrollBehavior) {
  const row = track.value
  row?.scrollTo({ left: want.value * row.clientWidth, behavior })
}

function go(step: number) {
  const next = Math.min(Math.max(want.value + step, 0), props.images.length - 1)
  if (next === want.value) return
  want.value = next
  zoom.value = null
  const still = window.matchMedia('(prefers-reduced-motion: reduce)').matches
  // After the zoomed look is gone from the row.
  nextTick(() => scrollToWanted(still ? 'auto' : 'smooth'))
}

function onScroll() {
  const row = track.value
  if (!row || !row.clientWidth) return
  index.value = Math.round(row.scrollLeft / row.clientWidth)
  clearTimeout(settleTimer)
  settleTimer = setTimeout(() => {
    want.value = index.value
  }, SETTLE_MS)
}

watch(index, () => {
  zoom.value = null
})

// --- Zoom, dragging and clicks -------------------------------------------------------------

function currentSlide(): HTMLElement | undefined {
  return track.value?.children[index.value] as HTMLElement | undefined
}

// Keeps the zoomed picture from being dragged further than its own edges.
function withinEdges(x: number, y: number): { x: number, y: number } {
  const slide = currentSlide()
  const picture = slide?.querySelector<HTMLElement>('.viewer__picture')
  if (!slide || !picture) return { x: 0, y: 0 }
  const maxX = Math.max(0, (picture.offsetWidth * ZOOM - slide.clientWidth) / 2)
  const maxY = Math.max(0, (picture.offsetHeight * ZOOM - slide.clientHeight) / 2)
  return {
    x: Math.min(Math.max(x, -maxX), maxX),
    y: Math.min(Math.max(y, -maxY), maxY),
  }
}

function toggleZoom(picture: HTMLElement, event: MouseEvent) {
  if (zoom.value) {
    zoom.value = null
    return
  }
  // The point under the pointer stays where it is.
  const box = picture.getBoundingClientRect()
  zoom.value = withinEdges(
    (box.left + box.width / 2 - event.clientX) * (ZOOM - 1),
    (box.top + box.height / 2 - event.clientY) * (ZOOM - 1),
  )
  want.value = index.value
}

function onClick(event: MouseEvent) {
  if (moved) return
  const target = event.target as HTMLElement
  if (!target.classList.contains('viewer__picture')) {
    lastTap = null
    // The second click of a double click on the card must not close what the first opened.
    if (event.detail < 2) close()
    return
  }
  // Counted here, not with "dblclick", which not every phone browser sends.
  const isDouble
    = lastTap !== null
      && event.timeStamp - lastTap.time < DOUBLE_TAP_MS
      && Math.hypot(event.clientX - lastTap.x, event.clientY - lastTap.y) < DOUBLE_TAP_PIXELS
  if (!isDouble) {
    lastTap = { time: event.timeStamp, x: event.clientX, y: event.clientY }
    return
  }
  lastTap = null
  if (target.parentElement === currentSlide()) toggleZoom(target, event)
}

function endPress() {
  press = null
  dragging.value = false
}

function onPointerDown(event: PointerEvent) {
  // A second finger: a pinch, which is neither a drag nor a click.
  if (!event.isPrimary) {
    moved = true
    endPress()
    return
  }
  if (event.button !== 0) return
  moved = false
  press = {
    id: event.pointerId,
    x: event.clientX,
    y: event.clientY,
    panX: zoom.value?.x ?? 0,
    panY: zoom.value?.y ?? 0,
  }
}

function onPointerMove(event: PointerEvent) {
  if (!press || event.pointerId !== press.id) return
  // The button was released outside the window.
  if (event.pointerType === 'mouse' && !(event.buttons & 1)) {
    endPress()
    return
  }
  const dx = event.clientX - press.x
  const dy = event.clientY - press.y
  if (!moved && Math.hypot(dx, dy) < DRAG_PIXELS) return
  moved = true
  if (!zoom.value) return
  // Captured only now: a captured pointer would also take the click away from the picture.
  if (!dragging.value) track.value?.setPointerCapture(event.pointerId)
  dragging.value = true
  zoom.value = withinEdges(press.panX + dx, press.panY + dy)
}

// The browser took the gesture over (a swipe or a pinch).
function onPointerCancel() {
  moved = true
  endPress()
}

function onTouchStart(event: TouchEvent) {
  const touch = event.touches.length === 1 ? event.touches[0] : undefined
  touchStart = touch ? { x: touch.clientX, y: touch.clientY } : null
}

function onTouchCancel() {
  touchStart = null
}

function onTouchEnd(event: TouchEvent) {
  const touch = event.changedTouches[0]
  if (!touchStart || !touch || zoom.value || pinched.value) return
  const dx = touch.clientX - touchStart.x
  const dy = touch.clientY - touchStart.y
  touchStart = null
  if (dy > SWIPE_CLOSE_PIXELS && dy > 2 * Math.abs(dx)) close()
}

// --- Page listeners ------------------------------------------------------------------------

// Caught on the window before anything else: the page's shortcuts must not act behind the
// viewer, also when the focus has fallen back to the body. Default actions (Tab, Enter on
// a button, Esc closing the dialog) still happen.
function onKeydown(event: KeyboardEvent) {
  event.stopPropagation()
  if (event.ctrlKey || event.metaKey || event.altKey) return
  if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return
  event.preventDefault()
  go(event.key === 'ArrowLeft' ? -1 : 1)
}

function onResize() {
  zoom.value = null
  scrollToWanted('auto')
}

function onViewportResize() {
  pinched.value = (window.visualViewport?.scale ?? 1) > 1.01
}

onMounted(() => {
  const page = document.documentElement
  pageStyle = { overflow: page.style.overflow, scrollbarGutter: page.style.scrollbarGutter }
  // The place of a visible scrollbar is kept, so the page behind does not shift.
  if (window.innerWidth > page.clientWidth) page.style.scrollbarGutter = 'stable'
  page.style.overflow = 'hidden'

  dialog.value?.showModal()
  closeButton.value?.focus()
  if (track.value) track.value.scrollLeft = props.start * track.value.clientWidth

  // A copy of the state, because vue-router keeps its own fields there; same address.
  // An entry left over from before a page reload is used again.
  if (!hasEntry()) window.history.pushState({ ...window.history.state, [HISTORY_FIELD]: true }, '')

  window.addEventListener('popstate', onPopstate)
  window.addEventListener('keydown', onKeydown, true)
  window.addEventListener('resize', onResize)
  window.visualViewport?.addEventListener('resize', onViewportResize)
  onViewportResize()
})

onBeforeUnmount(() => {
  window.removeEventListener('popstate', onPopstate)
  window.removeEventListener('keydown', onKeydown, true)
  window.removeEventListener('resize', onResize)
  window.visualViewport?.removeEventListener('resize', onViewportResize)
  clearTimeout(settleTimer)
  document.documentElement.style.overflow = pageStyle.overflow
  document.documentElement.style.scrollbarGutter = pageStyle.scrollbarGutter
  // Removed by something else, for example the feed loading again.
  removeEntry()
})
</script>

<template>
  <Teleport to="body">
    <!-- "close" covers a browser that closes the dialog without asking with "cancel". -->
    <dialog ref="dialog" class="viewer" aria-label="Picture viewer" @cancel.prevent="close" @close="close">
      <header class="viewer__head">
        <div class="viewer__about">
          <span class="viewer__title">{{ title }}</span>
          <span class="viewer__time">{{ time }}</span>
        </div>
        <a
          v-if="original"
          class="viewer__button"
          :href="original"
          target="_blank"
          rel="noopener noreferrer"
          @click="emit('openOriginal')"
        >
          Open original
        </a>
        <button ref="closeButton" class="viewer__button" type="button" title="Close" aria-label="Close" @click="close">
          <AppIcon name="close" />
        </button>
      </header>

      <div
        ref="track"
        class="viewer__track"
        :class="{ 'viewer__track--zoomed': zoom, 'viewer__track--pinched': pinched }"
        @scroll.passive="onScroll"
        @click="onClick"
        @pointerdown="onPointerDown"
        @pointermove="onPointerMove"
        @pointerup="endPress"
        @pointercancel="onPointerCancel"
        @touchstart.passive="onTouchStart"
        @touchend.passive="onTouchEnd"
        @touchcancel.passive="onTouchCancel"
      >
        <div v-for="(image, position) in images" :key="image.key" class="viewer__slide">
          <img
            class="viewer__picture"
            :class="{
              'viewer__picture--zoomed': zoom && position === index,
              'viewer__picture--dragged': dragging,
            }"
            :style="zoom && position === index ? { transform: `translate(${zoom.x}px, ${zoom.y}px) scale(${ZOOM})` } : undefined"
            referrerpolicy="no-referrer"
            :src="pictureSource(image)"
            :alt="`Picture ${position + 1} of ${images.length}`"
            draggable="false"
          >
          <!-- Fetches the large picture out of sight; on failure the preview stays. -->
          <img
            v-if="loadsLarge(image, position)"
            class="viewer__loader"
            referrerpolicy="no-referrer"
            :src="image.large"
            alt=""
            @load="markLoaded(image.key)"
          >
        </div>
      </div>

      <footer v-if="images.length > 1" class="viewer__foot">
        <button
          class="viewer__button"
          type="button"
          title="Previous picture"
          aria-label="Previous picture"
          :disabled="want === 0"
          @click="go(-1)"
        >
          <AppIcon name="previous" />
        </button>
        <span class="viewer__count" aria-live="polite">{{ index + 1 }} / {{ images.length }}</span>
        <button
          class="viewer__button"
          type="button"
          title="Next picture"
          aria-label="Next picture"
          :disabled="want === images.length - 1"
          @click="go(1)"
        >
          <AppIcon name="next" />
        </button>
      </footer>
    </dialog>
  </Teleport>
</template>
