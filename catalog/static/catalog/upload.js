const csrf = document.querySelector('#csrf-form input[name=csrfmiddlewaretoken]')?.value;
const statusBox = document.getElementById('upload-progress');

async function uploadFiles(files, folderMode) {
  if (!files.length) return;
  let done = 0;
  const failed = [];
  statusBox.textContent = `Загрузка: 0 из ${files.length}`;
  for (const file of files) {
    const form = new FormData();
    form.append('file', file);
    form.append('path', folderMode ? file.webkitRelativePath : file.name);
    try {
      const response = await fetch('/upload/', { method: 'POST', headers: { 'X-CSRFToken': csrf }, body: form, credentials: 'same-origin' });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || 'Ошибка сервера');
    } catch (error) {
      failed.push(`${file.name}: ${error.message}`);
    }
    done++;
    statusBox.textContent = `Загрузка: ${done} из ${files.length}${failed.length ? ` · ошибок: ${failed.length}` : ''}`;
  }
  if (failed.length) {
    statusBox.textContent += ` · ${failed.slice(0, 3).join('; ')}`;
  } else {
    statusBox.textContent += ' · Готово. Обновите страницу, чтобы увидеть изображения.';
  }
}

document.getElementById('file-picker')?.addEventListener('change', e => uploadFiles([...e.target.files], false));
document.getElementById('folder-picker')?.addEventListener('change', e => uploadFiles([...e.target.files], true));
