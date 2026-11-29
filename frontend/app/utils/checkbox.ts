// A checkbox that starts a request shows the stored state, not the click: the box is set
// back at once, and the model moves it when the request succeeds. After a failed request
// Vue would not touch the box (its bound value did not change), so it would keep the click
// and the next click would send the wrong value.
export function showStoredState(event: Event, stored: boolean): void {
  (event.target as HTMLInputElement).checked = stored
}
