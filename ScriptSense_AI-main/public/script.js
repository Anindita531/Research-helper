document.addEventListener('DOMContentLoaded', () => {
    const form = document.getElementById('evalForm');
    const extractBtn = document.getElementById('extractBtn');
    const loader = document.getElementById('loader');
    const loaderText = document.getElementById('loaderText');
    const loaderSub = document.getElementById('loaderSub');
    const results = document.getElementById('results');
    const placeholder = document.getElementById('placeholder');
    const downloadExcelBtn = document.getElementById('downloadExcelBtn');
    const bulkOptions = document.getElementById('bulkOptions');
    const scriptsInput = document.getElementById('scripts');

    let currentBulkResults = [];
    let currentMode = 'single';

    document.querySelectorAll('input[name="evalMode"]').forEach(radio => {
        radio.onchange = (e) => {
            currentMode = e.target.value;
            if (currentMode === 'bulk') {
                scriptsInput.multiple = true;
                document.getElementById('fileLabelText').textContent = 'Choose Multiple PDFs/Images';
                document.getElementById('scriptLabel').innerHTML = 'Upload Handwritten Answer Scripts <span class="required">*</span>';
                bulkOptions.style.display = 'block';
            } else {
                scriptsInput.multiple = false;
                document.getElementById('fileLabelText').textContent = 'Choose PDF or Image';
                document.getElementById('scriptLabel').innerHTML = 'Upload Handwritten Answer Script <span class="required">*</span>';
                bulkOptions.style.display = 'none';
            }
            scriptsInput.value = '';
            document.getElementById('scriptsName').textContent = 'No file chosen';
        };
    });

    const modelPdfInput = document.getElementById('modelPdf');
    if (modelPdfInput) {
        modelPdfInput.onchange = e => {
            document.getElementById('modelPdfName').textContent = e.target.files[0]?.name || 'No file chosen';
        };
    }

    if (scriptsInput) {
        scriptsInput.onchange = e => {
            const count = e.target.files.length;
            if (currentMode === 'bulk') {
                document.getElementById('scriptsName').textContent = count? `${count} files selected` : 'No files chosen';
            } else {
                document.getElementById('scriptsName').textContent = e.target.files[0]?.name || 'No file chosen';
            }
        };
    }

    document.querySelectorAll('.tab').forEach(tab => {
        tab.onclick = () => {
            document.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
            document.querySelectorAll('.tab-content').forEach(c => c.classList.remove('active'));
            tab.classList.add('active');
            document.getElementById(tab.dataset.tab)?.classList.add('active');
        };
    });

    extractBtn.onclick = async () => {
        const scriptFiles = document.getElementById('scripts').files;
        if (scriptFiles.length!== 1) {
            alert('Please select exactly 1 file for text extraction');
            return;
        }

        const formData = new FormData();
        formData.append('script', scriptFiles[0]);
        showLoader('Extracting text from all pages...', 'This may take 2-5 minutes for long scripts');

        try {
            const res = await fetch('/extract-text', { method: 'POST', body: formData });
            const data = await res.json();
            if (!res.ok) throw new Error(data.error);

            hideLoader();
            document.getElementById('singleResult')?.classList.remove('hidden');
            document.querySelector('.bulk-results')?.classList.add('hidden');

            document.getElementById('marks').textContent = '-';
            document.getElementById('maxMarksOut').textContent = '-';
            document.getElementById('scoreFill').style.width = '0%';

            const fullText = `Roll No: ${data.roll_no}\nName: ${data.name}\n\n---Full Answer (${data.transcription.length} chars)---\n\n${data.transcription}`;
            document.getElementById('transcriptionOut').textContent = fullText;
            document.getElementById('feedbackOut').textContent = 'Run full evaluation to get marks';
            document.querySelector('#breakdownTable tbody').innerHTML = '';

            results.classList.remove('hidden');
            document.querySelector('.tab[data-tab="transcription"]')?.click();
        } catch (err) {
            hideLoader();
            alert('Extraction Error: ' + err.message);
            placeholder?.classList.remove('hidden');
        }
    };

    form.onsubmit = async (e) => {
        e.preventDefault();
        const files = document.getElementById('scripts').files;

        if (files.length === 0) {
            alert('Please select at least one student script');
            return;
        }

        const formData = new FormData(form);

        if (currentMode === 'single') {
            showLoader('Evaluating answer script...', 'Processing all pages. This may take 3-5 minutes for long scripts');

            try {
                const res = await fetch('/evaluate', { method: 'POST', body: formData });
                const data = await res.json();
                if (!res.ok) throw new Error(data.error);

                displaySingleResult(data);
            } catch (err) {
                hideLoader();
                alert('Evaluation Error: ' + err.message);
                placeholder?.classList.remove('hidden');
            }
        } else {
            showLoader(`Processing ${files.length} files...`, 'Each file may have multiple pages. This may take 5-10 minutes');

            try {
                const res = await fetch('/evaluate-bulk', { method: 'POST', body: formData });
                const data = await res.json();
                if (!res.ok) throw new Error(data.error);

                currentBulkResults = data.results;
                displayBulkResults(data.results);
            } catch (err) {
                hideLoader();
                alert('Evaluation Error: ' + err.message);
                placeholder?.classList.remove('hidden');
            }
        }
    };

    if (downloadExcelBtn) {
        downloadExcelBtn.onclick = async () => {
            if (currentBulkResults.length === 0) {
                alert('No results to download');
                return;
            }

            const excelFileName = document.getElementById('excelFileName').value || 'evaluation_results';
            const subjectName = document.getElementById('subjectName').value || 'General';

            try {
                const res = await fetch('/download-excel', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({
                        results: currentBulkResults,
                        file_name: excelFileName,
                        subject_name: subjectName
                    })
                });

                if (!res.ok) throw new Error('Download failed');

                const blob = await res.blob();
                const url = window.URL.createObjectURL(blob);
                const a = document.createElement('a');
                a.href = url;

                const contentDisposition = res.headers.get('content-disposition');
                let filename = `${excelFileName}.xlsx`;
                if (contentDisposition) {
                    const match = contentDisposition.match(/filename="?(.+)"?/i);
                    if (match) filename = match[1];
                }

                a.download = filename;
                a.click();
                window.URL.revokeObjectURL(url);
            } catch (err) {
                alert('Error: ' + err.message);
            }
        };
    }

    document.getElementById('downloadPdfBtn').onclick = async () => {
        const res = await fetch('/download-pdf', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({
                roll_no: 'N/A',
                name: 'N/A',
                marks_obtained: document.getElementById('marks')?.textContent || '0',
                max_marks: document.getElementById('maxMarksOut')?.textContent || '0',
                transcription: document.getElementById('transcriptionOut')?.textContent || '',
                feedback: document.getElementById('feedbackOut')?.textContent || ''
            })
        });
        const blob = await res.blob();
        const url = window.URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = 'evaluation_report.pdf';
        a.click();
        window.URL.revokeObjectURL(url);
    };

    function showLoader(text, subtext) {
        placeholder?.classList.add('hidden');
        results?.classList.add('hidden');
        loader?.classList.remove('hidden');
        if (text && loaderText) loaderText.textContent = text;
        if (subtext && loaderSub) loaderSub.textContent = subtext;
    }

    function hideLoader() {
        loader?.classList.add('hidden');
        placeholder?.classList.add('hidden');
        results?.classList.remove('hidden');
    }

    function displaySingleResult(data) {
        hideLoader();

        const singleResult = document.getElementById('singleResult');
        const bulkResults = document.querySelector('.bulk-results');

        if (singleResult) singleResult.classList.remove('hidden');
        if (bulkResults) bulkResults.classList.add('hidden');

        document.getElementById('marks').textContent = data.marks_obtained;
        document.getElementById('maxMarksOut').textContent = data.max_marks;
        document.getElementById('scoreFill').style.width = `${(data.marks_obtained / data.max_marks) * 100}%`;

        const fullText = `Roll No: ${data.roll_no}\nName: ${data.name}\n\n---Full Answer (${data.transcription.length} chars)---\n\n${data.transcription}`;
        document.getElementById('transcriptionOut').textContent = fullText;
        document.getElementById('feedbackOut').textContent = data.feedback;

        const tbody = document.querySelector('#breakdownTable tbody');
        if (tbody) {
            tbody.innerHTML = '';
            data.question_wise?.forEach(q => {
                tbody.innerHTML += `
                    <tr>
                        <td><strong>${q.question}</strong></td>
                        <td>${q.marks}</td>
                        <td>${q.breakdown.keyword}</td>
                        <td>${q.breakdown.semantic}</td>
                        <td>${q.breakdown.rubric}</td>
                    </tr>
                `;
            });
        }

        document.querySelector('.tab[data-tab="transcription"]')?.click();
    }

    function displayBulkResults(results) {
        hideLoader();

        const tbody = document.querySelector('#bulkTable tbody');
        if (!tbody) {
            console.error('bulkTable tbody not found');
            return;
        }

        tbody.innerHTML = '';

        results.forEach((r, idx) => {
            const tr = document.createElement('tr');
            const percent = ((r.marks_obtained / r.max_marks) * 100).toFixed(1);
            tr.innerHTML = `
                <td>${idx + 1}</td>
                <td>${r.roll_no || 'N/A'}</td>
                <td>${r.name || 'N/A'}</td>
                <td><strong>${r.marks_obtained}/${r.max_marks}</strong></td>
                <td>${percent}%</td>
                <td class="feedback-cell" title="${r.feedback || ''}">${r.feedback || ''}</td>
            `;
            tbody.appendChild(tr);
        });

        document.querySelector('.bulk-results')?.classList.remove('hidden');
        document.getElementById('singleResult')?.classList.add('hidden');
        results?.classList.remove('hidden');
    }
});