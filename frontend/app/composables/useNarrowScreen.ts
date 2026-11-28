// Phone layout: below this width the sidebar becomes a slide-in menu.
// Keep it the same as the "max-width" of the phone block in assets/css/main.css.
const NARROW_QUERY = '(max-width: 760px)'

// True while the window is as narrow as a phone; follows rotation and resizing.
export function useNarrowScreen() {
  const narrow = ref(false)
  let query: MediaQueryList | null = null

  function update() {
    narrow.value = query?.matches ?? false
  }

  onMounted(() => {
    query = window.matchMedia(NARROW_QUERY)
    update()
    query.addEventListener('change', update)
  })
  onBeforeUnmount(() => query?.removeEventListener('change', update))

  return narrow
}
