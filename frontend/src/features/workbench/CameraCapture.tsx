// 由 main.tsx 拆分而来：函数体保持原样，仅补齐模块边界。
import React from "react";
import { Camera, X } from "lucide-react";
import { useDialog } from "../../shared/ui";

export function CameraCapture({ onCapture, onClose }: {
  onCapture: (file: File) => void;
  onClose: () => void;
}) {
  const dialogRef = useDialog(onClose);
  const videoRef = React.useRef<HTMLVideoElement | null>(null);
  const streamRef = React.useRef<MediaStream | null>(null);
  const [error, setError] = React.useState("");
  const [ready, setReady] = React.useState(false);

  React.useEffect(() => {
    let cancelled = false;
    if (!navigator.mediaDevices?.getUserMedia) {
      setError("当前浏览器不支持摄像头，请改用文件上传。");
      return;
    }
    navigator.mediaDevices
      .getUserMedia({ video: { facingMode: "environment" }, audio: false })
      .then((stream) => {
        if (cancelled) {
          stream.getTracks().forEach((track) => track.stop());
          return;
        }
        streamRef.current = stream;
        if (videoRef.current) {
          videoRef.current.srcObject = stream;
          videoRef.current.play().catch(() => setError("无法播放摄像头画面"));
        }
        setReady(true);
      })
      .catch(() => setError("无法打开摄像头，请检查权限或改用文件上传。"));
    return () => {
      cancelled = true;
      streamRef.current?.getTracks().forEach((track) => track.stop());
    };
  }, []);

  function capture() {
    const video = videoRef.current;
    if (!video) return;
    const canvas = document.createElement("canvas");
    canvas.width = video.videoWidth;
    canvas.height = video.videoHeight;
    const context = canvas.getContext("2d");
    if (!context) return;
    context.drawImage(video, 0, 0);
    canvas.toBlob((blob) => {
      if (!blob) return;
      const file = new File([blob], `拍摄_${Date.now()}.jpg`, { type: "image/jpeg" });
      onCapture(file);
      onClose();
    }, "image/jpeg", 0.92);
  }

  return (
    <div className="modal-mask" onClick={onClose}>
      <div ref={dialogRef} className="modal-card camera-modal" onClick={(event) => event.stopPropagation()} role="dialog" aria-modal="true" aria-label="拍摄照片">
        <div className="modal-head">
          <strong>拍摄材料照片</strong>
          <button type="button" onClick={onClose} aria-label="关闭"><X size={16} /></button>
        </div>
        <div className="camera-view">
          <video ref={videoRef} playsInline muted />
        </div>
        {error && <div className="error">{error}</div>}
        <div className="camera-actions">
          <button type="button" className="primary-action" onClick={capture} disabled={!ready}>
            <Camera size={18} /> 拍照并加入
          </button>
          <button type="button" className="secondary-action" onClick={onClose}>取消</button>
        </div>
      </div>
    </div>
  );
}

