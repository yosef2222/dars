// Suggest the browser's zone once; the visible field remains editable.
const registration = document.querySelector('[data-timezone-form]');
if (registration && !registration.querySelector('.field-invalid')) {
  const field = registration.querySelector('[name="timezone"]');
  try {
    const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
    if (field && [...field.options].some(option => option.value === zone)) field.value = zone;
  } catch (_) { /* Keep the visible Muscat suggestion when detection is unavailable. */ }
}

