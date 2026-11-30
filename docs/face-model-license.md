# Face Detection & Recognition Model License Notice

## Default Development Pack: InsightFace (`buffalo_l`)

PubliVex Phase 4 defaults to InsightFace's `buffalo_l` pack (`det_10g` SCRFD detector + `w600k_r50` ResNet-50 ArcFace recognizer compiled via ONNX Runtime):

- **Model attribution:** InsightFace (`https://github.com/deepinsight/insightface`)
- **Pretrained weights license constraint:** InsightFace states that its pretrained model weights (including `buffalo_l`, `w600k_r50`, `det_10g`) are provided **for non-commercial research purposes only**, as WebFace600K and related training corpora carry research-only / non-commercial dataset restrictions.
- **Software code vs. weights:** Notice the distinction between InsightFace's Apache/MIT repository code and pretrained checkpoint weights (`*.onnx` inside `buffalo_l.zip`).

---

## Operational Guidance Before Production or Commercial Deployment

1. **Do NOT deploy `buffalo_l` (or other research-only checkpoints) in commercial or operational public-safety deployments** without obtaining an explicit commercial license or swapping to a commercially licensed / custom-trained ONNX model pack.
2. **UI visibility:** The Admin **Settings -> Face Engine Model Status** card explicitly surfaces this non-commercial research-use notice at runtime alongside the loaded model version, dimension, and device provider.
3. **Model swapping:** Because `FaceEmbedding` records `model_name`, `model_version`, `dimension`, `detector_name`, `detector_version`, `alignment_spec`, and `embedding_normalization`, swapping to a licensed model pack automatically flags incompatible profiles as `needs_reenrollment` cleanly without corrupted cosine comparisons.
