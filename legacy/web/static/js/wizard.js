document.addEventListener("DOMContentLoaded", function () {
    document.querySelectorAll(".drop-zone").forEach(function (zone) {
        var input = zone.querySelector('input[type="file"]');

        zone.addEventListener("click", function () {
            if (input) input.click();
        });

        zone.addEventListener("dragover", function (e) {
            e.preventDefault();
            zone.classList.add("drag-over");
        });

        zone.addEventListener("dragleave", function () {
            zone.classList.remove("drag-over");
        });

        zone.addEventListener("drop", function (e) {
            e.preventDefault();
            zone.classList.remove("drag-over");
            if (input && e.dataTransfer.files.length) {
                input.files = e.dataTransfer.files;
                input.dispatchEvent(new Event("change", { bubbles: true }));
            }
        });
    });
});

function addRow(containerId, templateId) {
    var container = document.getElementById(containerId);
    var template = document.getElementById(templateId);
    if (container && template) {
        var clone = template.content.cloneNode(true);
        var index = container.children.length;
        clone.querySelectorAll("[name]").forEach(function (el) {
            el.name = el.name.replace("__INDEX__", index);
        });
        container.appendChild(clone);
    }
}

function removeRow(button) {
    button.closest(".dynamic-row").remove();
}
