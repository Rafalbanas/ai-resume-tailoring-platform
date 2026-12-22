// Keep URL bootstrap external: proxies may strip inline CSP nonces.
window.cvAppUrl = function(path) {
  const root = document.documentElement.dataset.appRoot || "";
  return root && path.startsWith('/') && !path.startsWith('//') && path !== root && !path.startsWith(root + '/') ? root + path : path;
};

document.addEventListener("DOMContentLoaded", () => {
  const status = document.querySelector("[data-profile-import-task]");
  if (!status || !/^[a-f0-9]{32}$/.test(status.dataset.profileImportTask)) return;
  const endpoint = window.cvAppUrl(`/tasks/${status.dataset.profileImportTask}`);
  const update = async () => {
    try {
      const response = await fetch(endpoint, {cache: "no-store"});
      if (!response.ok) return;
      const task = await response.json();
      if (!["queued", "running"].includes(task.status)) {
        window.location.reload();
        return;
      }
      status.querySelector("[data-import-stage]").textContent = `${task.stage} · ${task.status}`;
      setTimeout(update, 1500);
    } catch {
      // The manual Check status link remains usable after a network error.
    }
  };
  setTimeout(update, 1000);
});

document.addEventListener("submit", (event) => {
  const message = event.target.dataset.confirm;
  if (message && !window.confirm(message)) event.preventDefault();
  if (!event.defaultPrevented && event.target.hasAttribute("data-document-export")) {
    const form = event.target;
    if (form.dataset.exportPending) {
      event.preventDefault();
      return;
    }
    form.dataset.exportPending = "1";
    const button = form.querySelector('button[type="submit"]');
    button.dataset.originalText = button.textContent;
    button.disabled = true;
    button.textContent = "Waiting / generating PDF and DOCX…";
  }
});

document.addEventListener("DOMContentLoaded", () => {
  const editableCV = document.querySelector(".cv-text-editor");
  if (editableCV) {
    const savedText = editableCV.value;
    document.addEventListener("submit", (event) => {
      if (event.target !== editableCV.form && editableCV.value !== savedText
          && !window.confirm("You have unsaved manual CV edits. Continue without saving them?")) {
        event.preventDefault();
        event.stopImmediatePropagation();
      }
    }, true);
  }
  document.querySelectorAll("[data-loading-form]").forEach(form => {
    form.addEventListener("submit", () => {
      const button = form.querySelector('button[type="submit"]');
      if (button) { button.disabled = true; button.textContent = "Starting AI edit…"; }
      const status = form.querySelector("[data-loading-status]");
      if (status) status.textContent = "Your saved CV stays unchanged. Preparing a proposal for review…";
    });
  });
  const historySearch = document.getElementById("history-search");
  const historyType = document.getElementById("history-type");
  const historyMatch = document.getElementById("history-match");
  if (historySearch && historyType && historyMatch && !document.getElementById("history-sort")) {
    const items = [...document.querySelectorAll("[data-history-item]")];
    const count = document.getElementById("history-filter-count");
    const empty = document.getElementById("history-filter-empty");
    const filterHistory = () => {
      const query = historySearch.value.trim().toLocaleLowerCase();
      const type = historyType.value;
      const match = historyMatch.value;
      let visible = 0;
      for (const item of items) {
        const show = (!query || item.dataset.search.includes(query))
          && (type === "all" || item.dataset.entryType === type)
          && (match === "all" || item.dataset.match === match);
        item.hidden = !show;
        if (show) visible += 1;
      }
      historyMatch.disabled = type === "analysis";
      count.textContent = `Showing ${visible} of ${items.length} entries`;
      empty.hidden = visible !== 0;
    };
    historySearch.addEventListener("input", filterHistory);
    historyType.addEventListener("change", filterHistory);
    historyMatch.addEventListener("change", filterHistory);
    filterHistory();
  }

  const resumePreview = document.getElementById("resume-preview");
  const previewEnlarge = document.getElementById("preview-enlarge");
  const previewFit = document.getElementById("preview-fit");
  if (resumePreview && previewEnlarge && previewFit) {
    const setPreviewZoom = (enlarged) => {
      resumePreview.classList.toggle("preview-enlarged", enlarged);
      previewEnlarge.setAttribute("aria-pressed", String(enlarged));
      if (!enlarged) resumePreview.scrollLeft = 0;
    };
    previewEnlarge.addEventListener("click", () => setPreviewZoom(true));
    previewFit.addEventListener("click", () => setPreviewZoom(false));
  }
  const photoInput = document.getElementById("profile-photo-input");
  const photoPreview = document.getElementById("photo-preview");
  const cropX = document.getElementById("crop-x");
  const cropY = document.getElementById("crop-y");
  if (photoInput && photoPreview) {
    const updatePosition = () => {
      const image = photoPreview.querySelector("img");
      if (image) image.style.objectPosition = `${cropX.value}% ${cropY.value}%`;
    };
    photoInput.addEventListener("change", () => {
      const file = photoInput.files[0];
      if (!file) return;
      photoPreview.innerHTML = "";
      const image = document.createElement("img");
      image.alt = "Crop preview";
      image.src = URL.createObjectURL(file);
      image.onload = () => URL.revokeObjectURL(image.src);
      photoPreview.appendChild(image);
      updatePosition();
    });
    cropX.addEventListener("input", updatePosition);
    cropY.addEventListener("input", updatePosition);
  }

  let toastTimer = null;
  const showToast = (message, kind = "info", duration = 6000) => {
    const toast = document.getElementById("quick-photo-toast");
    if (!toast) return;
    toast.textContent = message;
    toast.className = `quick-photo-toast ${kind}`;
    toast.hidden = false;
    if (toastTimer) clearTimeout(toastTimer);
    if (duration > 0) {
      toastTimer = setTimeout(() => { toast.hidden = true; }, duration);
    }
  };

  const quickAvatar = document.getElementById("quick-photo-avatar");
  const quickDialog = document.getElementById("quick-photo-dialog");
  const cropDialog = document.getElementById("quick-photo-crop-dialog");
  if (quickAvatar && (quickDialog || cropDialog)) {
    const quickFile = document.getElementById("quick-photo-file");
    const photoOptionsBtn = document.getElementById("preview-photo-options-btn");
    const adjustBtn = document.getElementById("quick-photo-adjust");
    const useButton = document.getElementById("quick-photo-use");
    const hideButton = document.getElementById("quick-photo-hide");
    const removeButton = document.getElementById("quick-photo-remove");
    const quickStatus = document.getElementById("quick-photo-status");
    const cropViewport = document.getElementById("crop-viewport");
    const cropImage = document.getElementById("crop-image");
    const cropZoomSlider = document.getElementById("crop-zoom-slider");
    const cropSaveBtn = document.getElementById("crop-save-btn");
    const cropCancelBtn = document.getElementById("crop-cancel-btn");
    const cropStatus = document.getElementById("crop-photo-status");
    const slug = (quickDialog || cropDialog).dataset.slug;
    const csrf = (quickDialog || cropDialog).dataset.csrf;

    const V = 240;
    let currentCropFile = null;
    let panX = 0;
    let panY = 0;
    let zoom = 1.0;
    let isDragging = false;
    let startX = 0;
    let startY = 0;
    let initialPanX = 0;
    let initialPanY = 0;

    const request = async (path, options = {}) => {
      showToast("Saving…", "info", 0);
      try {
        const response = await fetch(cvAppUrl(`/preview/${encodeURIComponent(slug)}/photo${path}`), {
          method: "POST",
          credentials: "same-origin",
          headers: {"X-CSRF-Token": csrf, ...(options.headers || {})},
          body: options.body,
        });
        let result = {};
        try {
          result = await response.json();
        } catch (_) {}
        if (!response.ok || result.ok === false) {
          const err = result.error || response.statusText || "Could not update the profile photo.";
          showToast(`Upload failed (HTTP ${response.status}): ${err}`, "error", 8000);
          if (quickStatus) {
            quickStatus.textContent = `HTTP ${response.status}: ${err}`;
            quickStatus.classList.add("error");
          }
          return false;
        }
        showToast("Photo updated! Refreshing preview…", "success", 2000);
        setTimeout(() => {
          window.location.href = window.location.pathname + "?v=" + Date.now();
        }, 350);
        return true;
      } catch (error) {
        showToast(`Network error: ${error.message || "Request failed"}`, "error", 8000);
        if (quickStatus) {
          quickStatus.textContent = error.message || "Network error";
          quickStatus.classList.add("error");
        }
        return false;
      }
    };

    const uploadFileDirect = (file, cropX = 50, cropY = 50, cropZoom = 1.0) => {
      if (!file) return;
      const name = file.name || "";
      const isKnownExt = /\.(jpe?g|png|webp|heic|heif|tiff?)$/i.test(name);
      const isImageMime = file.type && file.type.startsWith("image/");
      if (!isImageMime && !isKnownExt && file.type) {
        showToast("Please select a supported image file (JPEG, PNG, WEBP, or HEIC).", "error", 6000);
        return;
      }
      const data = new FormData();
      data.append("photo", file, name || `upload_${Date.now()}.${(file.type && file.type.split("/")[1]) || "jpg"}`);
      data.append("crop_x", cropX);
      data.append("crop_y", cropY);
      data.append("crop_zoom", cropZoom);
      request("", {body: data});
    };

    const updateCropTransform = () => {
      if (!cropImage) return;
      const scale = (cropImage._baseScale || 1) * zoom;
      const dispW = (cropImage._natW || V) * scale;
      const dispH = (cropImage._natH || V) * scale;
      const minPanX = V - dispW;
      const maxPanX = 0;
      const minPanY = V - dispH;
      const maxPanY = 0;
      panX = Math.min(maxPanX, Math.max(minPanX, panX));
      panY = Math.min(maxPanY, Math.max(minPanY, panY));

      cropImage.style.width = `${dispW}px`;
      cropImage.style.height = `${dispH}px`;
      cropImage.style.transform = `translate(${panX}px, ${panY}px)`;
    };

    const openCropModal = (sourceUrl, file = null) => {
      currentCropFile = file;
      zoom = 1.0;
      if (cropZoomSlider) cropZoomSlider.value = "1";
      if (cropStatus) cropStatus.textContent = "";
      if (quickDialog && quickDialog.open) quickDialog.close();
      if (cropImage) {
        cropImage.onload = () => {
          const natW = cropImage.naturalWidth || 600;
          const natH = cropImage.naturalHeight || 600;
          const baseScale = Math.max(V / natW, V / natH);
          cropImage._baseScale = baseScale;
          cropImage._natW = natW;
          cropImage._natH = natH;
          panX = (V - natW * baseScale) / 2;
          panY = (V - natH * baseScale) / 2;
          updateCropTransform();
        };
        cropImage.onerror = () => {
          // Fallback if browser cannot decode blob (e.g. HEIC on unsupported browser)
          if (file) uploadFileDirect(file);
        };
        cropImage.src = sourceUrl;
      }
      if (cropDialog) cropDialog.showModal();
    };

    if (cropZoomSlider) {
      cropZoomSlider.addEventListener("input", () => {
        const oldZoom = zoom;
        zoom = parseFloat(cropZoomSlider.value);
        const centerImgX = (V / 2 - panX) / oldZoom;
        const centerImgY = (V / 2 - panY) / oldZoom;
        panX = V / 2 - centerImgX * zoom;
        panY = V / 2 - centerImgY * zoom;
        updateCropTransform();
      });
    }

    if (cropViewport) {
      cropViewport.addEventListener("mousedown", (e) => {
        isDragging = true;
        startX = e.clientX;
        startY = e.clientY;
        initialPanX = panX;
        initialPanY = panY;
      });
      window.addEventListener("mousemove", (e) => {
        if (!isDragging) return;
        panX = initialPanX + (e.clientX - startX);
        panY = initialPanY + (e.clientY - startY);
        updateCropTransform();
      });
      window.addEventListener("mouseup", () => { isDragging = false; });

      cropViewport.addEventListener("touchstart", (e) => {
        if (e.touches.length === 1) {
          isDragging = true;
          startX = e.touches[0].clientX;
          startY = e.touches[0].clientY;
          initialPanX = panX;
          initialPanY = panY;
        }
      }, {passive: true});
      window.addEventListener("touchmove", (e) => {
        if (!isDragging || e.touches.length !== 1) return;
        panX = initialPanX + (e.touches[0].clientX - startX);
        panY = initialPanY + (e.touches[0].clientY - startY);
        updateCropTransform();
      }, {passive: true});
      window.addEventListener("touchend", () => { isDragging = false; });
    }

    if (cropSaveBtn) {
      cropSaveBtn.addEventListener("click", () => {
        cropSaveBtn.disabled = true;
        cropSaveBtn.textContent = "Saving…";
        const scale = (cropImage._baseScale || 1) * zoom;
        const natW = cropImage._natW || V;
        const natH = cropImage._natH || V;
        const sx = Math.max(0, -panX / scale);
        const sy = Math.max(0, -panY / scale);
        const sSide = Math.min(natW, natH, V / scale);

        const maxLeft = Math.max(1, natW - sSide);
        const maxTop = Math.max(1, natH - sSide);
        const cropX = Math.max(0, Math.min(100, (sx / maxLeft) * 100));
        const cropY = Math.max(0, Math.min(100, (sy / maxTop) * 100));
        const cropZoom = zoom;

        try {
          const canvas = document.createElement("canvas");
          canvas.width = 600;
          canvas.height = 600;
          const ctx = canvas.getContext("2d");
          ctx.drawImage(cropImage, sx, sy, sSide, sSide, 0, 0, 600, 600);
          canvas.toBlob((blob) => {
            if (cropDialog) cropDialog.close();
            cropSaveBtn.disabled = false;
            cropSaveBtn.textContent = "Save crop";
            if (blob) {
              uploadFileDirect(blob, cropX, cropY, cropZoom);
            } else if (currentCropFile) {
              uploadFileDirect(currentCropFile, cropX, cropY, cropZoom);
            }
          }, "image/jpeg", 0.94);
        } catch (_) {
          if (cropDialog) cropDialog.close();
          cropSaveBtn.disabled = false;
          cropSaveBtn.textContent = "Save crop";
          if (currentCropFile) {
            uploadFileDirect(currentCropFile, cropX, cropY, cropZoom);
          }
        }
      });
    }

    if (cropCancelBtn) {
      cropCancelBtn.addEventListener("click", () => {
        if (cropDialog) cropDialog.close();
      });
    }

    quickAvatar.addEventListener("click", () => {
      if (quickAvatar.dataset.photoAvailable === "true") {
        if (quickDialog) quickDialog.showModal();
      }
    });

    quickAvatar.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        if (quickAvatar.dataset.photoAvailable === "true") {
          if (quickDialog) quickDialog.showModal();
        } else if (quickFile) {
          quickFile.click();
        }
      }
    });

    if (photoOptionsBtn) {
      photoOptionsBtn.addEventListener("click", () => {
        if (quickAvatar.dataset.photoAvailable === "true") {
          if (quickDialog) quickDialog.showModal();
        } else if (quickFile) {
          quickFile.click();
        }
      });
    }

    if (adjustBtn) {
      adjustBtn.addEventListener("click", () => {
        openCropModal(cvAppUrl(`/profile/photo/content?v=${Date.now()}`));
      });
    }

    if (quickFile) {
      quickFile.addEventListener("change", () => {
        const file = quickFile.files && quickFile.files[0];
        if (!file) return;
        try {
          const objectUrl = URL.createObjectURL(file);
          openCropModal(objectUrl, file);
        } catch (_) {
          uploadFileDirect(file);
        }
      });
    }

    const onDragOver = (e) => {
      e.preventDefault();
      e.stopPropagation();
      quickAvatar.classList.add("dragover");
    };
    const onDragLeave = (e) => {
      e.preventDefault();
      e.stopPropagation();
      quickAvatar.classList.remove("dragover");
    };
    const onDrop = (e) => {
      e.preventDefault();
      e.stopPropagation();
      quickAvatar.classList.remove("dragover");
      const files = e.dataTransfer?.files;
      if (files && files.length > 0) {
        try {
          const objectUrl = URL.createObjectURL(files[0]);
          openCropModal(objectUrl, files[0]);
        } catch (_) {
          uploadFileDirect(files[0]);
        }
      }
    };
    quickAvatar.addEventListener("dragenter", onDragOver);
    quickAvatar.addEventListener("dragover", onDragOver);
    quickAvatar.addEventListener("dragleave", onDragLeave);
    quickAvatar.addEventListener("drop", onDrop);

    document.addEventListener("paste", (event) => {
      const tag = event.target?.tagName?.toLowerCase();
      if (tag === "input" || tag === "textarea") return;
      const items = Array.from(event.clipboardData?.items || []);
      const fileItem = items.find(
        (item) => item.kind === "file" && (item.type.startsWith("image/") || !item.type),
      );
      if (fileItem) {
        const file = fileItem.getAsFile();
        if (file) {
          event.preventDefault();
          try {
            const objectUrl = URL.createObjectURL(file);
            openCropModal(objectUrl, file);
          } catch (_) {
            uploadFileDirect(file);
          }
          return;
        }
      }
      const files = event.clipboardData?.files;
      if (files && files.length > 0) {
        const file = files[0];
        if (file.type.startsWith("image/") || /\.(jpe?g|png|webp|heic|heif|tiff?)$/i.test(file.name)) {
          event.preventDefault();
          try {
            const objectUrl = URL.createObjectURL(file);
            openCropModal(objectUrl, file);
          } catch (_) {
            uploadFileDirect(file);
          }
        }
      }
    });

    if (useButton) useButton.addEventListener("click", () => request("/use"));
    if (hideButton) hideButton.addEventListener("click", () => request("/hide"));
    if (removeButton) {
      removeButton.addEventListener("click", () => {
        if (window.confirm("Remove the saved profile photo?")) request("/remove");
      });
    }
  }

  const policyForm = document.getElementById("job-form") || document.getElementById("compare-form");
  if (policyForm) {
    const description = policyForm.querySelector("#job-description");
    const notice = document.getElementById("recruitment-notice");
    const consent = policyForm.querySelector('[name="policy_reviewed"]');
    const pastedPolicy = () => description.value.split(/\r?\n/).filter(line =>
      /\b(AI|ChatGPT|artificial intelligence)\b|sztuczn\S* inteligenc/i.test(line) &&
      /(?:do not|don['’]t|must not|cannot|may not|never) use|no AI(?: tools?)? allowed|not (permitted|allowed|accepted)|prohibited|forbidden|disqualif|only (permitted|allowed)|must disclose|zabronion|niedozwolon|zakaz (używania|korzystania)|nie (używaj|korzystaj)|dyskwalifik/i.test(line)
    ).join("\n");
    function checkNotice() {
      if (!notice || !consent) return;
      const manual = policyForm.querySelector("#cv-workflow")?.value === "custom";
      const text = policyForm.querySelector('[name="recruitment_notice"]').value || pastedPolicy();
      notice.hidden = manual || !text;
      notice.querySelector("blockquote").textContent = text;
    }
    description.addEventListener("input", () => { if (consent) consent.checked = false; checkNotice(); });
    policyForm.querySelector("#cv-workflow")?.addEventListener("change", checkNotice);
    policyForm.addEventListener("submit", event => {
      checkNotice();
      if (notice && !notice.hidden && consent && !consent.checked) {
        event.preventDefault();
        event.stopImmediatePropagation();
        consent.focus();
      }
    }, true);
    checkNotice();
  }
  const form = document.getElementById("job-form");
  if (!form) return;

  const urlInput = document.getElementById("job-url");
  const companyInput = document.getElementById("company");
  const roleInput = document.getElementById("role");
  const descriptionInput = document.getElementById("job-description");
  const deadlineInput = document.getElementById("offer-valid-until");
  const salaryInput = document.getElementById("salary-range");
  let salaryEdited = Boolean(salaryInput?.value);
  salaryInput?.addEventListener("input", () => { salaryEdited = true; });
  let deadlineEdited = Boolean(deadlineInput?.value);
  deadlineInput?.addEventListener("input", () => { deadlineEdited = true; });
  function fillDeadline(result) {
    if (deadlineInput && !deadlineEdited) deadlineInput.value = result.offer_valid_until || "";
    if (salaryInput && !salaryEdited) salaryInput.value = result.salary_range || "";
  }
  const fetchButton = document.getElementById("fetch-job");
  const submitButton = document.getElementById("submit");
  const submitLabel = document.getElementById("submit-label");
  const status = document.getElementById("fetch-status");
  let fetching = false;
  let submitting = false;
  const workflow = document.getElementById("cv-workflow");
  const customSource = document.getElementById("custom-source");
  const isCustom = () => workflow?.value === "custom";
  const isPaste = () => isCustom() && customSource?.value === "paste";
  const refreshWorkflow = () => {
    const custom = isCustom(), paste = isPaste();
    for (const id of ["job-identity-fields", "job-url-field", "offer-deadline-field", "offer-salary-field", "clean-job-text", "job-prompt-hint"]) {
      const node = document.getElementById(id);
      if (node) node.hidden = custom;
    }
    for (const id of ["custom-source-label", "custom-name-field", "custom-prompt-hint"]) {
      const node = document.getElementById(id);
      if (node) node.hidden = !custom;
    }
    document.getElementById("pasted-cv-field").hidden = !paste;
    document.getElementById("prompt-field").hidden = paste;
    document.getElementById("saved-source-field").hidden = paste;
    const truthTitle = document.querySelector(".truth-badge strong");
    const truthDetail = document.querySelector(".truth-badge small");
    if (truthTitle) truthTitle.textContent = paste ? "Original preserved" : "Truth Lock active";
    if (truthDetail) truthDetail.textContent = paste ? "Your pasted CV is the factual source" : "Only master profile facts can reach the CV";
    document.getElementById("prompt-label").textContent = custom ? "What would you like to change?" : "Job description";
    descriptionInput.minLength = custom ? 10 : 30;
    descriptionInput.placeholder = custom ? "Create a CV for a Technical Implementation Specialist. Emphasize verified troubleshooting, SQL and REST API experience…" : "Paste the complete job description here…";
    submitLabel.textContent = paste ? "Import CV" : custom ? "Generate CV" : "Analyze job";
  };
  workflow?.addEventListener("change", refreshWorkflow);
  customSource?.addEventListener("change", refreshWorkflow);
  document.getElementById("manual-cv")?.addEventListener("click", () => {
    workflow.value = "custom";
    customSource.value = "paste";
    workflow.dispatchEvent(new Event("change"));
    document.getElementById("pasted-cv").focus();
  });
  if (workflow) refreshWorkflow();

  async function jobRequest(url, options, timeout) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeout);
    try {
      const response = await fetch(url, {...options, signal: controller.signal});
      if (!response.ok) {
        const error = new Error("Request rejected");
        error.status = response.status;
        throw error;
      }
      return {status: response.status, data: await response.json()};
    } finally {
      clearTimeout(timer);
    }
  }

  function setStatus(message, kind = "") {
    status.textContent = message;
    status.className = `fetch-status ${kind}`.trim();
  }

  function showRecruitmentNotice(text) {
    const box = document.getElementById("recruitment-notice");
    const field = form.querySelector('[name="recruitment_notice"]');
    if (!box || !field) return;
    field.value = text || "";
    form.querySelector('[name="policy_reviewed"]').checked = false;
    box.querySelector("blockquote").textContent = field.value;
    box.hidden = !field.value;
  }
  urlInput?.addEventListener("input", () => showRecruitmentNotice(""));

  function fieldsAreComplete() {
    if (isPaste()) return document.getElementById("pasted-cv").value.trim().length > 0 || document.getElementById("cv-file").files.length > 0;
    if (isCustom()) return descriptionInput.value.trim().length >= 10;
    return companyInput.value.trim() && roleInput.value.trim() && descriptionInput.value.trim().length >= 30;
  }

  function offerFailureMessage(reason) {
    const messages = {
      blocked: "The job website rejected automatic fetching (HTTP 403/429).",
      unsupported_browser: "The job website returned an unsupported-browser page instead of the offer.",
      timeout: "Fetching the job website timed out.",
      fetch_failed: "The job website could not be downloaded.",
      description_unavailable: "The page was downloaded, but a complete job description could not be extracted.",
      unsafe_url: "This URL is not allowed. Use a public job offer URL.",
    };
    return `${messages[reason] || "Automatic fetching was unavailable."} Paste the offer and use Clean pasted job offer.`;
  }

  async function fetchJob() {
    const url = urlInput.value.trim();
    if (!url) {
      setStatus("Paste a job URL first.", "error");
      return false;
    }
    if (fetching) return false;
    const beforeFetch = [companyInput.value, roleInput.value, descriptionInput.value];
    fetching = true;
    fetchButton.disabled = true;
    fetchButton.textContent = "Fetching…";
    setStatus("Fetching the job offer…");
    try {
      const csrfToken = form.querySelector('[name="csrf_token"]').value;
      const {data: result} = await jobRequest(cvAppUrl("/api/extract-job-url"), {
        method: "POST",
        credentials: "same-origin",
        headers: {"Content-Type": "application/json", "X-CSRF-Token": csrfToken},
        body: JSON.stringify({url}),
      }, 60000);
      if (result.extraction_method === "manual_required" || !result.job_description) {
        if (result.recruitment_notice) showRecruitmentNotice(result.recruitment_notice);
        fillDeadline(result);
        if (result.company || result.role) {
          if (companyInput.value === beforeFetch[0] && !beforeFetch[0].trim()) companyInput.value = result.company || "";
          if (roleInput.value === beforeFetch[1] && !beforeFetch[1].trim()) roleInput.value = result.role || "";
          setStatus("Only offer metadata is available; the full description could not be fetched. Paste the full offer and use Clean pasted job offer before analysis.", "error");
        } else {
          setStatus(offerFailureMessage(result.failure_reason), "error");
        }
        return false;
      }
      if ([companyInput.value, roleInput.value, descriptionInput.value].some((value, index) => value !== beforeFetch[index])) {
        setStatus("You edited the offer while fetching. Your changes were kept; fetch again to replace them.", "error");
        return false;
      }
      companyInput.value = result.company || "";
      roleInput.value = result.role || "";
      descriptionInput.value = result.job_description;
      showRecruitmentNotice(result.recruitment_notice);
      fillDeadline(result);
      setStatus("Job details fetched. Review and edit them before analysis.", "success");
      return fieldsAreComplete();
    } catch (error) {
      const message = error.name === "AbortError" ? offerFailureMessage("timeout")
        : error.status === 401 ? "Your session expired. Sign in again to fetch the offer."
        : error.status === 403 ? "The application rejected this request. Refresh the page and try again."
        : error.status === 429 ? "Too many requests to the application. Wait a moment and try again."
        : "The application could not complete the request. Check your connection and try again.";
      setStatus(message, "error");
      return false;
    } finally {
      fetching = false;
      fetchButton.disabled = false;
      fetchButton.textContent = "Fetch job";
    }
  }

  const cleanButton = document.getElementById("clean-job-text");
  cleanButton?.addEventListener("click", async () => {
    if (fetching) return;
    const original = [companyInput.value, roleInput.value, descriptionInput.value];
    fetching = true;
    cleanButton.disabled = true;
    fetchButton.disabled = true;
    setStatus("Cleaning the copied offer…");
    try {
      const {data: result} = await jobRequest(cvAppUrl("/api/clean-job-text"), {
        method: "POST", credentials: "same-origin",
        headers: {"Content-Type": "application/json", "X-CSRF-Token": form.querySelector('[name="csrf_token"]').value},
        body: JSON.stringify({text: original[2], url: urlInput.value.trim()}),
      }, 15000);
      if (result.extraction_method === "manual_required" || !result.job_description) {
        setStatus("Not enough offer text found. Your text was kept; paste the full offer or edit it manually.", "error");
        return;
      }
      if ([companyInput.value, roleInput.value, descriptionInput.value].some((v, i) => v !== original[i])) {
        setStatus("You edited the offer while cleaning. Your changes were kept.", "error");
        return;
      }
      companyInput.value = original[0] || result.company || "";
      roleInput.value = original[1] || result.role || "";
      descriptionInput.value = result.job_description;
      if (result.recruitment_notice) showRecruitmentNotice(result.recruitment_notice);
      fillDeadline(result);
      setStatus("Offer cleaned. Review requirements, preferences and employment conditions before analysis.", "success");
    } catch (_) {
      setStatus("Could not clean this offer. Your pasted text was kept.", "error");
    } finally {
      fetching = false;
      cleanButton.disabled = false;
      fetchButton.disabled = false;
    }
  });

  fetchButton.addEventListener("click", fetchJob);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (submitting) return;
    if (fetching) {
      setStatus("Wait for the offer to finish loading or cleaning before analysis.");
      return;
    }
    if (!isCustom() && !fieldsAreComplete() && urlInput.value.trim()) {
      const ready = await fetchJob();
      if (ready && !form.querySelector('[name="recruitment_notice"]')?.value) form.requestSubmit();
      return;
    }
    if (!fieldsAreComplete()) {
      setStatus(isPaste() ? "Paste your CV first." : isCustom() ? "Enter at least 10 characters of CV instructions." : "Enter company, role, and at least 30 characters of the job description.", "error");
      return;
    }
    submitting = true;
    submitLabel.textContent = isPaste() ? "Importing…" : isCustom() ? "Starting generation…" : "Starting analysis…";
    submitButton.disabled = true;
    setStatus("Starting analysis…");
    try {
      const formData = new FormData(form);
      if (isPaste()) {
        const {data} = await jobRequest(cvAppUrl("/custom-cvs/import"), {
          method: "POST", headers: {"Accept": "application/json"}, body: formData,
        }, 60000);
        window.location.href = cvAppUrl(data.view_url);
        return;
      }
      const {status: responseStatus, data} = await jobRequest(cvAppUrl("/analyze"), {
        method: "POST",
        headers: { "Accept": "application/json" },
        body: formData,
      }, 20000);
      if (responseStatus !== 202) throw new Error("Unexpected response");
      window.location.href = cvAppUrl(data.view_url || `/tasks/${data.task_id}/view`);
    } catch (err) {
      if (err.status === 401 || err.status === 403) {
        setStatus("Your session expired or the request was rejected. Save your offer text, then refresh and sign in again.", "error");
      } else if (err.status === 429) {
        setStatus("Too many requests or queued analyses. Wait for current work to finish, then retry. Your text was kept.", "error");
      } else if (err.status === 422) {
        setStatus(isPaste() ? "Check the CV name and text (60,000 characters maximum). Use PDF/DOCX or paste plain text if file extraction fails. Your input was kept." : isCustom() ? "Check the CV instructions and name. Your text was kept." : "Check company, role and the complete job description. Your text was kept.", "error");
      } else if (err.status === 413) {
        setStatus("The input is too large. Shorten the instructions or paste the CV as plain text instead of uploading a large file.", "error");
      } else {
        setStatus(isPaste() ? "Could not confirm the import. Your input was kept. Check Saved pasted CVs before retrying." : "Could not confirm that generation started. Your text was kept. Check History before retrying to avoid starting it twice.", "error");
      }
    } finally {
      submitting = false;
      submitButton.disabled = false;
      if (workflow) refreshWorkflow(); else submitLabel.textContent = "Analyze job";
    }
  });

  const compareForm = document.getElementById("compare-form");
  if (compareForm) {
    compareForm.addEventListener("submit", async (event) => {
      const companyVal = compareForm.querySelector('[name="company"]')?.value.trim();
      const roleVal = compareForm.querySelector('[name="role"]')?.value.trim();
      const descVal = compareForm.querySelector('[name="job_description"]')?.value.trim();
      if (!companyVal || !roleVal || (descVal && descVal.length < 30)) {
        return; // Let standard HTML5 validation handle empty fields
      }
      event.preventDefault();
      const compBtn = compareForm.querySelector('button[type="submit"]');
      if (compBtn) {
        compBtn.disabled = true;
        compBtn.textContent = "Starting comparison…";
      }
      try {
        const formData = new FormData(compareForm);
        const res = await fetch(cvAppUrl("/compare"), {
          method: "POST",
          headers: { "Accept": "application/json" },
          body: formData,
        });
        if (res.status === 202) {
          const data = await res.json();
          window.location.href = cvAppUrl(data.view_url || `/tasks/${data.task_id}/view`);
          return;
        }
        // Native navigation gives validation pages their own CSP nonce.
        compareForm.submit();
      } catch (err) {
        compareForm.submit();
      }
    });
  }

  const ollamaModelSelect = document.getElementById('select-ollama-model');
  const ollamaEngineOption = document.getElementById('ollama-engine-option');
  if (ollamaModelSelect && ollamaEngineOption) {
    ollamaModelSelect.addEventListener('change', () => {
      const value = ollamaModelSelect.value;
      const defaultValue = ollamaModelSelect.dataset.default;
      const modelName = value !== "" ? value : defaultValue;
      ollamaEngineOption.textContent = `Ollama (${modelName})`;
    });
  }
});

const providerSelect = document.getElementById('llm_provider');
const providerOrder = document.getElementById('provider-order');
if (providerSelect && providerOrder) {
  const updateOrder = () => {
    const primary = providerSelect.value === 'gemini' ? 'Gemini' : 'Ollama';
    const secondary = primary === 'Gemini' ? 'Ollama' : 'Gemini';
    providerOrder.textContent = 'Order: ' + primary + (providerOrder.dataset.fallback === 'true' ? ' → ' + secondary : ' (fallback disabled)');
  };
  providerSelect.addEventListener('change', updateOrder);
  updateOrder();
}
window.addEventListener('pageshow', event => { if (event.persisted) window.location.reload(); });

// A selected level takes effect only after a server-validated form submission.
document.querySelectorAll('.truth-lock-form').forEach(form => {
  const slider = form.querySelector('input[name="level"]');
  const value = form.querySelector('.truth-lock-value');
  const mode = form.querySelector('.truth-lock-mode');
  slider.addEventListener('input', () => {
    const level = Number(slider.value);
    value.value = slider.value;
    mode.textContent = level === 1 ? 'Full source validation' : level === 0
      ? 'Manual editing of all sections' : 'Manual Skills; all other sections source-validated';
  });
});

document.querySelectorAll('input[name="tailoring_level"]').forEach(slider => {
  slider.addEventListener('input', () => {
    slider.form.querySelector('.tailoring-value').value = slider.value;
  });
});

window.addEventListener("pageshow", () => {
  document.querySelectorAll("form[data-document-export]").forEach((form) => {
    delete form.dataset.exportPending;
    const button = form.querySelector('button[type="submit"]');
    if (button.dataset.originalText) {
      button.textContent = button.dataset.originalText;
      button.disabled = false;
    }
  });
});
