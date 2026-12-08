"use client";
import { useRef, useState } from "react";

export function UploadDropzone({
  onUpload,
  uploading,
  error,
  accept = ".pdf,.txt",
  hint = "Supports PDF and TXT files",
  allowCamera = false,
}: {
  onUpload: (file: File) => void;
  uploading: boolean;
  error: string | null;
  /** The <input accept="..."> list. Defaults keep the Documents page unchanged. */
  accept?: string;
  /** The small grey line under the title. */
  hint?: string;
  /** Show a "Take a photo" button that opens the phone camera. Ignored by desktop browsers. */
  allowCamera?: boolean;
}) {
  const fileRef = useRef<HTMLInputElement>(null);
  const cameraRef = useRef<HTMLInputElement>(null);
  const [dragOver, setDragOver] = useState(false);

  const handleDrop = (e: React.DragEvent) => {
    e.preventDefault();
    setDragOver(false);
    const file = e.dataTransfer.files?.[0];
    if (file) onUpload(file);
  };

  return (
    <div>
      <div
        onClick={() => !uploading && fileRef.current?.click()}
        onDragOver={(e) => { e.preventDefault(); setDragOver(true); }}
        onDragLeave={() => setDragOver(false)}
        onDrop={handleDrop}
        style={{
          border: dragOver
            ? "2px solid #6366F1"
            : "2px dashed #2E3248",
          borderRadius: 12,
          padding: "40px 20px",
          display: "flex",
          flexDirection: "column",
          alignItems: "center",
          justifyContent: "center",
          gap: 10,
          cursor: uploading ? "not-allowed" : "pointer",
          background: dragOver ? "rgba(99,102,241,0.05)" : "#1A1D27",
          transition: "all 0.15s ease",
        }}
      >
        <div
          style={{
            width: 48,
            height: 48,
            background: "#22263A",
            borderRadius: 12,
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            fontSize: 22,
            color: "#475569",
          }}
        >
          {uploading ? "⏳" : "⬆"}
        </div>
        <p style={{ fontSize: 14, fontWeight: 500, color: "#94A3B8", margin: 0 }}>
          {uploading ? "Uploading..." : "Drag & drop or click to upload"}
        </p>
        <p style={{ fontSize: 12, color: "#475569", margin: 0 }}>
          {hint}
        </p>
        {allowCamera && (
          <button
            type="button"
            disabled={uploading}
            onClick={(e) => {
              e.stopPropagation(); // do not also open the file picker behind it
              cameraRef.current?.click();
            }}
            style={{
              marginTop: 4,
              padding: "7px 16px",
              borderRadius: 8,
              fontSize: 13,
              color: "#94A3B8",
              background: "#22263A",
              border: "1px solid #2E3248",
              cursor: uploading ? "not-allowed" : "pointer",
            }}
          >
            📷 Take a photo
          </button>
        )}
        <input
          ref={fileRef}
          type="file"
          accept={accept}
          onChange={(e) => {
            const file = e.target.files?.[0];
            if (file) onUpload(file);
            e.target.value = ""; // let the same file be chosen again later
          }}
          style={{ display: "none" }}
        />
        {allowCamera && (
          <input
            ref={cameraRef}
            type="file"
            accept="image/*"
            capture="environment"
            onChange={(e) => {
              const file = e.target.files?.[0];
              if (file) onUpload(file);
              e.target.value = "";
            }}
            style={{ display: "none" }}
          />
        )}
      </div>

      {error && (
        <div
          style={{
            marginTop: 12,
            padding: "10px 14px",
            background: "rgba(239,68,68,0.08)",
            border: "1px solid rgba(239,68,68,0.2)",
            borderRadius: 8,
            fontSize: 13,
            color: "#EF4444",
          }}
        >
          ⚠ {error}
        </div>
      )}
    </div>
  );
}