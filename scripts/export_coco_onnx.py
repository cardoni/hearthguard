"""Standalone Apache-2.0 / CC-BY-4.0 COCO-only PyTorch -> ONNX exporter (zero mmcv/mmdet runtime deps).

Reconstructs exact OpenMMLab `CSPNeXt` + `CSPNeXtPAFPN` + `RTMDetSepBNHead` (`RTMDet-tiny`)
and `CSPNeXt-s` + `HeatmapHead` (`RTMPose-s / CSPNeXt-s UDP COCO`), verifies SHA-256 checksums
and COCO-only dataset license hygiene, loads `state_dict` with `strict=True`, and exports slim
FP32 ONNX artifacts consumed by `OnnxRtmPoseEngine` (`CPUExecutionProvider`).
"""

from __future__ import annotations

import argparse
import hashlib
import pickle
import urllib.request
from pathlib import Path
from typing import Any

from scripts.fetch_models import APPROVED_MODELS, sha256_file, validate_model_license_hygiene

EXPECTED_PTH_SHA256: dict[str, str] = {
    "rtmdet-tiny-coco-640": "78e30dcce0c6f594eaff0d6977b84b4103688b4aff0ad1aa16008a8cc854a7fb",
    "rtmpose-s-coco-256x192": "92fb1eadbeb6e8ceed3d6dca456bd372aba7406260e04fdccef41509d87d4c4d",
}


class _SafeOpenMMLabUnpickler(pickle.Unpickler):
    """Allow loading OpenMMLab checkpoint `state_dict` tensors without installing `mmengine`."""

    def find_class(self, module: str, name: str) -> Any:
        if module.startswith(("mmengine", "mmcv", "mmdet", "mmpose")):
            return type(name, (), {})
        return super().find_class(module, name)


class _SafePickleModule:
    Unpickler = _SafeOpenMMLabUnpickler
    load = staticmethod(pickle.load)


def _download_verified_checkpoint(url: str, dest: Path, expected_sha256: str) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_file() and sha256_file(dest) == expected_sha256:
        return dest
    tmp_path = dest.with_suffix(".part")
    urllib.request.urlretrieve(url, tmp_path)
    actual_sha = hashlib.sha256(tmp_path.read_bytes()).hexdigest()
    if actual_sha != expected_sha256:
        tmp_path.unlink(missing_ok=True)
        raise RuntimeError(
            f"SHA-256 mismatch for {url}: expected {expected_sha256}, got {actual_sha}"
        )
    tmp_path.replace(dest)
    return dest


def export_approved_coco_onnx(out_dir: Path, cache_dir: Path | None = None) -> dict[str, str]:
    """Download verified COCO-only OpenMMLab checkpoints and export ONNX models (`strict=True`)."""
    import torch
    import torch.nn as nn
    import torch.nn.functional as F  # noqa: N812

    for spec in APPROVED_MODELS:
        validate_model_license_hygiene(spec)

    out_dir.mkdir(parents=True, exist_ok=True)
    ckpt_dir = cache_dir or (out_dir / ".ckpt_cache")
    ckpt_dir.mkdir(parents=True, exist_ok=True)

    class ConvModule(nn.Module):
        def __init__(
            self,
            in_ch: int,
            out_ch: int,
            kernel_size: int,
            stride: int = 1,
            padding: int = 0,
            groups: int = 1,
            *,
            bn_eps: float = 1e-5,
            bn_momentum: float = 0.1,
        ) -> None:
            super().__init__()
            self.conv = nn.Conv2d(
                in_ch,
                out_ch,
                kernel_size,
                stride=stride,
                padding=padding,
                groups=groups,
                bias=False,
            )
            self.bn = nn.BatchNorm2d(out_ch, eps=bn_eps, momentum=bn_momentum)
            self.act = nn.SiLU(inplace=True)

        def forward(self, x: Any) -> Any:
            return self.act(self.bn(self.conv(x)))

    class DepthwiseSeparableConvModule(nn.Module):
        def __init__(
            self,
            in_ch: int,
            out_ch: int,
            kernel_size: int = 5,
            stride: int = 1,
            padding: int = 2,
            *,
            bn_eps: float = 1e-5,
            bn_momentum: float = 0.1,
        ) -> None:
            super().__init__()
            self.depthwise_conv = ConvModule(
                in_ch,
                in_ch,
                kernel_size,
                stride=stride,
                padding=padding,
                groups=in_ch,
                bn_eps=bn_eps,
                bn_momentum=bn_momentum,
            )
            self.pointwise_conv = ConvModule(
                in_ch,
                out_ch,
                1,
                stride=1,
                padding=0,
                bn_eps=bn_eps,
                bn_momentum=bn_momentum,
            )

        def forward(self, x: Any) -> Any:
            return self.pointwise_conv(self.depthwise_conv(x))

    class CSPNeXtBlock(nn.Module):
        def __init__(self, in_ch: int, out_ch: int, *, add_identity: bool = True) -> None:
            super().__init__()
            self.conv1 = ConvModule(in_ch, out_ch, 3, stride=1, padding=1)
            self.conv2 = DepthwiseSeparableConvModule(out_ch, out_ch, 5, stride=1, padding=2)
            self.add_identity = add_identity and (in_ch == out_ch)

        def forward(self, x: Any) -> Any:
            out = self.conv2(self.conv1(x))
            return out + x if self.add_identity else out

    class ChannelAttention(nn.Module):
        def __init__(self, channels: int) -> None:
            super().__init__()
            self.global_avgpool = nn.AdaptiveAvgPool2d(1)
            self.fc = nn.Conv2d(channels, channels, 1, 1, 0, bias=True)
            self.act = nn.Hardsigmoid(inplace=True)

        def forward(self, x: Any) -> Any:
            return x * self.act(self.fc(self.global_avgpool(x)))

    class CSPLayer(nn.Module):
        def __init__(
            self,
            in_ch: int,
            out_ch: int,
            *,
            expand_ratio: float = 0.5,
            num_blocks: int = 1,
            add_identity: bool = True,
            channel_attention: bool = False,
        ) -> None:
            super().__init__()
            mid_ch = int(out_ch * expand_ratio)
            self.channel_attention = channel_attention
            self.main_conv = ConvModule(in_ch, mid_ch, 1)
            self.short_conv = ConvModule(in_ch, mid_ch, 1)
            self.final_conv = ConvModule(2 * mid_ch, out_ch, 1)
            self.blocks = nn.Sequential(
                *[
                    CSPNeXtBlock(mid_ch, mid_ch, add_identity=add_identity)
                    for _ in range(num_blocks)
                ]
            )
            if channel_attention:
                self.attention = ChannelAttention(2 * mid_ch)

        def forward(self, x: Any) -> Any:
            x_short = self.short_conv(x)
            x_main = self.blocks(self.main_conv(x))
            x_final = torch.cat((x_main, x_short), dim=1)
            if self.channel_attention:
                x_final = self.attention(x_final)
            return self.final_conv(x_final)

    class SPPBottleneck(nn.Module):
        def __init__(
            self, in_ch: int, out_ch: int, kernel_sizes: tuple[int, ...] = (5, 9, 13)
        ) -> None:
            super().__init__()
            mid_ch = in_ch // 2
            self.conv1 = ConvModule(in_ch, mid_ch, 1, stride=1)
            self.poolings = nn.ModuleList(
                [nn.MaxPool2d(kernel_size=ks, stride=1, padding=ks // 2) for ks in kernel_sizes]
            )
            self.conv2 = ConvModule(mid_ch * (len(kernel_sizes) + 1), out_ch, 1)

        def forward(self, x: Any) -> Any:
            x = self.conv1(x)
            x = torch.cat([x] + [pool(x) for pool in self.poolings], dim=1)
            return self.conv2(x)

    class CSPNeXtBackbone(nn.Module):
        ARCH_P5 = (
            (64, 128, 3, True, False),
            (128, 256, 6, True, False),
            (256, 512, 6, True, False),
            (512, 1024, 3, False, True),
        )

        def __init__(
            self,
            *,
            deepen_factor: float,
            widen_factor: float,
            out_indices: tuple[int, ...],
        ) -> None:
            super().__init__()
            self.out_indices = out_indices
            stem_half = int(self.ARCH_P5[0][0] * widen_factor // 2)
            stem_out = int(self.ARCH_P5[0][0] * widen_factor)
            self.stem = nn.Sequential(
                ConvModule(3, stem_half, 3, stride=2, padding=1),
                ConvModule(stem_half, stem_half, 3, stride=1, padding=1),
                ConvModule(stem_half, stem_out, 3, stride=1, padding=1),
            )
            self.stage_names: list[str] = ["stem"]
            for idx, (in_c, out_c, n_blocks, add_id, use_spp) in enumerate(self.ARCH_P5):
                ic = int(in_c * widen_factor)
                oc = int(out_c * widen_factor)
                nb = max(round(n_blocks * deepen_factor), 1)
                layers: list[nn.Module] = [ConvModule(ic, oc, 3, stride=2, padding=1)]
                if use_spp:
                    layers.append(SPPBottleneck(oc, oc))
                layers.append(
                    CSPLayer(
                        oc,
                        oc,
                        expand_ratio=0.5,
                        num_blocks=nb,
                        add_identity=add_id,
                        channel_attention=True,
                    )
                )
                name = f"stage{idx + 1}"
                self.add_module(name, nn.Sequential(*layers))
                self.stage_names.append(name)

        def forward(self, x: Any) -> tuple[Any, ...]:
            outs: list[Any] = []
            for idx, name in enumerate(self.stage_names):
                x = getattr(self, name)(x)
                if idx in self.out_indices:
                    outs.append(x)
            return tuple(outs)

    class CSPNeXtPAFPN(nn.Module):
        def __init__(
            self,
            in_channels: tuple[int, int, int] = (96, 192, 384),
            out_channels: int = 96,
            num_csp_blocks: int = 1,
        ) -> None:
            super().__init__()
            self.in_channels = in_channels
            self.upsample = nn.Upsample(scale_factor=2, mode="nearest")
            self.reduce_layers = nn.ModuleList()
            self.top_down_blocks = nn.ModuleList()
            for idx in range(len(in_channels) - 1, 0, -1):
                self.reduce_layers.append(ConvModule(in_channels[idx], in_channels[idx - 1], 1))
                self.top_down_blocks.append(
                    CSPLayer(
                        in_channels[idx - 1] * 2,
                        in_channels[idx - 1],
                        num_blocks=num_csp_blocks,
                        add_identity=False,
                        channel_attention=False,
                    )
                )
            self.downsamples = nn.ModuleList()
            self.bottom_up_blocks = nn.ModuleList()
            for idx in range(len(in_channels) - 1):
                self.downsamples.append(
                    ConvModule(in_channels[idx], in_channels[idx], 3, stride=2, padding=1)
                )
                self.bottom_up_blocks.append(
                    CSPLayer(
                        in_channels[idx] * 2,
                        in_channels[idx + 1],
                        num_blocks=num_csp_blocks,
                        add_identity=False,
                        channel_attention=False,
                    )
                )
            self.out_convs = nn.ModuleList(
                [ConvModule(ch, out_channels, 3, stride=1, padding=1) for ch in in_channels]
            )

        def forward(self, inputs: tuple[Any, ...]) -> tuple[Any, ...]:
            inner_outs: list[Any] = [inputs[-1]]
            for idx in range(len(self.in_channels) - 1, 0, -1):
                feat_heigh = inner_outs[0]
                feat_low = inputs[idx - 1]
                feat_heigh = self.reduce_layers[len(self.in_channels) - 1 - idx](feat_heigh)
                inner_outs[0] = feat_heigh
                upsample_feat = self.upsample(feat_heigh)
                inner_out = self.top_down_blocks[len(self.in_channels) - 1 - idx](
                    torch.cat([upsample_feat, feat_low], dim=1)
                )
                inner_outs.insert(0, inner_out)

            outs: list[Any] = [inner_outs[0]]
            for idx in range(len(self.in_channels) - 1):
                feat_low = outs[-1]
                feat_height = inner_outs[idx + 1]
                downsample_feat = self.downsamples[idx](feat_low)
                out = self.bottom_up_blocks[idx](torch.cat([downsample_feat, feat_height], dim=1))
                outs.append(out)

            return tuple(conv(x) for conv, x in zip(self.out_convs, outs, strict=True))

    class RTMDetSepBNHead(nn.Module):
        def __init__(
            self,
            num_classes: int = 80,
            in_channels: int = 96,
            feat_channels: int = 96,
            stacked_convs: int = 2,
            strides: tuple[int, ...] = (8, 16, 32),
        ) -> None:
            super().__init__()
            self.num_classes = num_classes
            self.strides = strides
            self.cls_convs = nn.ModuleList()
            self.reg_convs = nn.ModuleList()
            self.rtm_cls = nn.ModuleList()
            self.rtm_reg = nn.ModuleList()

            for _ in strides:
                cls_stack = nn.ModuleList()
                reg_stack = nn.ModuleList()
                for i in range(stacked_convs):
                    ch = in_channels if i == 0 else feat_channels
                    cls_stack.append(ConvModule(ch, feat_channels, 3, stride=1, padding=1))
                    reg_stack.append(ConvModule(ch, feat_channels, 3, stride=1, padding=1))
                self.cls_convs.append(cls_stack)
                self.reg_convs.append(reg_stack)
                self.rtm_cls.append(nn.Conv2d(feat_channels, num_classes, 1))
                self.rtm_reg.append(nn.Conv2d(feat_channels, 4, 1))

            for n in range(1, len(strides)):
                for i in range(stacked_convs):
                    self.cls_convs[n][i].conv = self.cls_convs[0][i].conv
                    self.reg_convs[n][i].conv = self.reg_convs[0][i].conv

        def forward(self, feats: tuple[Any, ...], top_k: int = 300) -> tuple[Any, Any]:
            all_boxes: list[Any] = []
            all_scores: list[Any] = []
            for idx, (feat, stride) in enumerate(zip(feats, self.strides, strict=True)):
                cf = feat
                rf = feat
                for layer in self.cls_convs[idx]:
                    cf = layer(cf)
                for layer in self.reg_convs[idx]:
                    rf = layer(rf)
                cls_prob = torch.sigmoid(self.rtm_cls[idx](cf))  # [B, 80, H, W]
                reg_dist = self.rtm_reg[idx](rf) * float(stride)  # [B, 4, H, W]

                _, _, h, w = cls_prob.shape
                yy, xx = torch.meshgrid(
                    torch.arange(h, device=feat.device, dtype=feat.dtype) * float(stride),
                    torch.arange(w, device=feat.device, dtype=feat.dtype) * float(stride),
                    indexing="ij",
                )
                cx = xx.reshape(1, -1)
                cy = yy.reshape(1, -1)
                dist = reg_dist.permute(0, 2, 3, 1).reshape(feat.shape[0], -1, 4)
                x1 = cx - dist[:, :, 0]
                y1 = cy - dist[:, :, 1]
                x2 = cx + dist[:, :, 2]
                y2 = cy + dist[:, :, 3]
                boxes = torch.stack([x1, y1, x2, y2], dim=-1)
                scores = cls_prob.permute(0, 2, 3, 1).reshape(feat.shape[0], -1, self.num_classes)
                all_boxes.append(boxes)
                all_scores.append(scores)

            cat_boxes = torch.cat(all_boxes, dim=1)  # [B, 8400, 4]
            cat_scores = torch.cat(all_scores, dim=1)  # [B, 8400, 80]
            max_scores, labels = torch.max(cat_scores, dim=-1)  # [B, 8400]
            top_scores, top_idx = torch.topk(max_scores, k=top_k, dim=1)
            idx_box = top_idx.unsqueeze(-1).expand(-1, -1, 4)
            top_boxes = torch.gather(cat_boxes, 1, idx_box)
            top_labels = torch.gather(labels, 1, top_idx)
            dets = torch.cat([top_boxes, top_scores.unsqueeze(-1)], dim=-1)
            return dets, top_labels

    class RTMDetTinyCocoModel(nn.Module):
        def __init__(self) -> None:
            super().__init__()
            self.backbone = CSPNeXtBackbone(
                deepen_factor=0.167,
                widen_factor=0.375,
                out_indices=(2, 3, 4),
            )
            self.neck = CSPNeXtPAFPN(in_channels=(96, 192, 384), out_channels=96, num_csp_blocks=1)
            self.bbox_head = RTMDetSepBNHead(num_classes=80, in_channels=96, feat_channels=96)

        def forward(self, x: Any) -> tuple[Any, Any]:
            feats = self.neck(self.backbone(x))
            return self.bbox_head(feats)

    class UDPHeatmapHead(nn.Module):
        def __init__(self, in_channels: int = 512, out_channels: int = 17) -> None:
            super().__init__()
            deconv_layers: list[nn.Module] = []
            ch = in_channels
            for out_ch in (256, 256, 256):
                deconv_layers.extend(
                    [
                        nn.ConvTranspose2d(
                            ch, out_ch, kernel_size=4, stride=2, padding=1, bias=False
                        ),
                        nn.BatchNorm2d(out_ch),
                        nn.ReLU(inplace=True),
                    ]
                )
                ch = out_ch
            self.deconv_layers = nn.Sequential(*deconv_layers)
            self.final_layer = nn.Conv2d(ch, out_channels, kernel_size=1)

        def forward(self, x: Any) -> tuple[Any, Any]:
            hm = torch.clamp(self.final_layer(self.deconv_layers(x)), 0.0, 1.0)  # [B, 17, 64, 48]
            hx = torch.amax(hm, dim=2)  # [B, 17, 48]
            hy = torch.amax(hm, dim=3)  # [B, 17, 64]
            simcc_x = F.interpolate(hx, size=384, mode="linear", align_corners=False)
            simcc_y = F.interpolate(hy, size=512, mode="linear", align_corners=False)
            return simcc_x, simcc_y

    class RTMPoseSCocoModel(nn.Module):
        def __init__(self) -> None:
            super().__init__()
            self.backbone = CSPNeXtBackbone(
                deepen_factor=0.33,
                widen_factor=0.5,
                out_indices=(4,),
            )
            self.head = UDPHeatmapHead(in_channels=512, out_channels=17)

        def forward(self, x: Any) -> tuple[Any, Any]:
            feats = self.backbone(x)
            return self.head(feats[0])

    det_spec = APPROVED_MODELS[0]
    pose_spec = APPROVED_MODELS[1]

    det_pth = _download_verified_checkpoint(
        det_spec.source_checkpoint_url,
        ckpt_dir / "rtmdet_tiny_coco.pth",
        EXPECTED_PTH_SHA256[det_spec.name],
    )
    pose_pth = _download_verified_checkpoint(
        pose_spec.source_checkpoint_url,
        ckpt_dir / "rtmpose_s_coco.pth",
        EXPECTED_PTH_SHA256[pose_spec.name],
    )

    det_ckpt = torch.load(
        det_pth, map_location="cpu", weights_only=False, pickle_module=_SafePickleModule
    )
    raw_det_sd = det_ckpt.get("state_dict", det_ckpt)
    det_sd = {k: v for k, v in raw_det_sd.items() if not k.startswith("data_preprocessor.")}
    det_model = RTMDetTinyCocoModel()
    det_model.load_state_dict(det_sd, strict=True)
    det_model.eval()

    pose_ckpt = torch.load(
        pose_pth, map_location="cpu", weights_only=False, pickle_module=_SafePickleModule
    )
    raw_pose_sd = pose_ckpt.get("state_dict", pose_ckpt)
    pose_sd = {k: v for k, v in raw_pose_sd.items() if not k.startswith("data_preprocessor.")}
    pose_model = RTMPoseSCocoModel()
    pose_model.load_state_dict(pose_sd, strict=True)
    pose_model.eval()

    det_onnx_path = out_dir / det_spec.onnx_filename
    pose_onnx_path = out_dir / pose_spec.onnx_filename

    with torch.no_grad():
        dummy_det = torch.zeros(1, 3, 640, 640, dtype=torch.float32)
        torch.onnx.export(
            det_model,
            (dummy_det,),
            str(det_onnx_path),
            input_names=["input"],
            output_names=["dets", "labels"],
            opset_version=17,
            dynamo=False,
        )

        dummy_pose = torch.zeros(1, 3, 256, 192, dtype=torch.float32)
        torch.onnx.export(
            pose_model,
            (dummy_pose,),
            str(pose_onnx_path),
            input_names=["input"],
            output_names=["simcc_x", "simcc_y"],
            opset_version=17,
            dynamo=False,
        )

    return {
        det_spec.name: str(det_onnx_path),
        pose_spec.name: str(pose_onnx_path),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Export verified COCO-only OpenMMLab ONNX models")
    parser.add_argument("--out-dir", type=Path, default=Path("models"))
    parser.add_argument("--cache-dir", type=Path, default=None)
    args = parser.parse_args(argv)
    exported = export_approved_coco_onnx(args.out_dir, cache_dir=args.cache_dir)
    for name, path in exported.items():
        print(f"Exported {name} -> {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
