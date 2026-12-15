# ANDI 3D 빌드

`newsradar/static/andi/andi.js`는 이 폴더의 `src/andi.js`와 three.js를 esbuild로 묶은 파일입니다.
서버에는 Node가 없어서 묶은 결과도 저장소에 넣습니다. `src/andi.js`를 고쳤다면 다시 묶어 주세요.

```bash
cd tools/andi && npm ci && npm run build
```

대체 그림(`andi-light.webp`, `andi-dark.webp`)은 3D를 띄우지 못할 때(WebGL 없음, 데이터 절약 모드, 받기 실패)
보이는 정지 화면입니다. 모습을 바꿨다면 Playwright가 있는 환경에서 다시 만듭니다.

```bash
cd tools/andi && npm run poster
```

모델과 three.js의 저작자 표시는 `newsradar/static/andi/CREDITS.txt`에 있습니다.
