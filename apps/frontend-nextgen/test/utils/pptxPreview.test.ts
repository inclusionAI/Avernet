/**
 * @jest-environment jsdom
 *
 * pptxPreview 纯函数单测(自老前端 ocb apps/frontend src/utils/__tests__/pptxPreview.test.ts
 * 移植,change add-pptx-session-file-preview)。
 *
 * 覆盖 emuToPx(EMU→px 换算)、extractTextFromSlideXml(a:p/a:t 文本抽取)。
 * 这两个是渲染管线的基础叶子函数:坐标算错会致形状/图片错位,文本抽错会致幻灯片空白。
 * renderPptxHTML 编排(zip + DOMParser + 组装)走手动 AC(devs 上传真实 .pptx 验证)——
 * 与老版同裁定:其内含 fflate 动态 import(),本仓 jest 无 --experimental-vm-modules/
 * dynamic-import 转译基建,不为测试环境新增 babel 插件或 dev 依赖。
 */
import { emuToPx, extractTextFromSlideXml } from '@/utils/pptxPreview';

const NS = {
  p: 'http://schemas.openxmlformats.org/presentationml/2006/main',
  a: 'http://schemas.openxmlformats.org/drawingml/2006/main',
};

function wrapSlide(inner: string): string {
  return `<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<p:sld xmlns:p="${NS.p}" xmlns:a="${NS.a}"><p:cSld><p:spTree>${inner}</p:spTree></p:cSld></p:sld>`;
}

describe('pptxPreview', () => {
  describe('emuToPx', () => {
    it('914400 EMU = 96 px(1 inch @ 96dpi 基准)', () => {
      expect(emuToPx(914400)).toBe(96);
    });

    it('9525 EMU ≈ 1 px', () => {
      expect(emuToPx(9525)).toBeCloseTo(1, 5);
    });

    it('0 EMU = 0 px', () => {
      expect(emuToPx(0)).toBe(0);
    });

    it('幻灯片宽 9144000 EMU(10in)→ 960 px', () => {
      expect(emuToPx(9144000)).toBe(960);
    });
  });

  describe('extractTextFromSlideXml', () => {
    it('抽取 a:p/a:t 文本,段落以换行拼接,段内多 run 拼接', () => {
      const xml = wrapSlide(
        `<p:sp><p:txBody>
           <a:p><a:r><a:t>标题</a:t></a:r></a:p>
           <a:p><a:r><a:t>第一行</a:t></a:r><a:r><a:t>第二行</a:t></a:r></a:p>
         </p:txBody></p:sp>`,
      );
      expect(extractTextFromSlideXml(xml)).toBe('标题\n第一行第二行');
    });

    it('多 sp 的文本汇总(跨形状)', () => {
      const xml = wrapSlide(
        `<p:sp><p:txBody><a:p><a:r><a:t>A</a:t></a:r></a:p></p:txBody></p:sp>
         <p:sp><p:txBody><a:p><a:r><a:t>B</a:t></a:r></a:p></p:txBody></p:sp>`,
      );
      expect(extractTextFromSlideXml(xml)).toBe('A\nB');
    });

    it('空段落 / 无 a:t 返回空串不报错', () => {
      const xml = wrapSlide(`<p:sp><p:txBody><a:p></a:p></p:txBody></p:sp>`);
      expect(extractTextFromSlideXml(xml)).toBe('');
    });

    it('a:t 含文本被转义实体时正确解码(&lt; &amp;)', () => {
      const xml = wrapSlide(
        `<p:sp><p:txBody><a:p><a:r><a:t>a&lt;b&gt;c &amp; d</a:t></a:r></a:p></p:txBody></p:sp>`,
      );
      expect(extractTextFromSlideXml(xml)).toBe('a<b>c & d');
    });
  });
});
