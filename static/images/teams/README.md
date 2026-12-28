# 팀 로고

화면은 이 폴더의 파일을 **원래 색 그대로** 팀 이름 앞에 보여 준다. 파일이 없는 팀은 팀 컬러 사각형으로 표시된다.
파일을 넣거나 바꾼 뒤에는 새로고침만 하면 된다(서버를 다시 띄울 필요 없음).

## 파일 이름

`<팀 id>.svg` — webp·png 도 된다(같은 팀에 여러 개면 svg → webp → png 순으로 고른다).

| 팀 | 파일 이름 | 상태 |
|---|---|---|
| 메르세데스 | `mercedes` | 있음 |
| 페라리 | `ferrari` | 있음 |
| 레드불 | `red_bull` | 있음 |
| 맥라렌 | `mclaren` | 있음 |
| 레이싱 불스 | `rb` | 있음 |
| 알핀 | `alpine` | 있음 |
| 하스 | `haas` | 있음 |
| 아우디 | `audi` | 있음 |
| 윌리엄스 | `williams` | 있음 |
| 애스턴 마틴 | `aston_martin` | 있음 |
| 캐딜락 | `cadillac` | 있음 |

## 어떤 파일이 좋은가

- **배경이 투명**하고 **어두운 바탕에서 보이는** 것. 검은 글자 로고는 안 보인다 — 팀이 따로 내는 흰색(반전) 판을 쓴다.
- 글자가 긴 로고보다 **엠블럼**(정사각형~가로 2배 정도). 표에서는 32×24px 칸에 들어간다.
- SVG 가 가장 좋고, PNG·WebP 라면 가로 200px 이상.
- SVG 에 스크립트가 들어 있으면 테스트가 막는다(`tests/test_teams.py`).

## 지금 들어 있는 파일의 출처

위키미디어 공용(퍼블릭 도메인)과 Simple Icons(CC0)의 벡터 엠블럼을 바탕으로, 보이는 영역을 엠블럼에 맞게 자르고 어두운 바탕에서 잘 보이도록 색만 맞췄다. 로고는 각 팀의 등록 상표이므로 팀을 가리키는 용도로만 쓴다.

| 파일 | 원본 | 바꾼 것 |
|---|---|---|
| `mercedes.svg` | [Mercedes-Benz free logo.svg](https://commons.wikimedia.org/wiki/File:Mercedes-Benz_free_logo.svg) | 회색을 흰색으로 |
| `mclaren.svg` | [Mclaren Logo 2021.svg](https://commons.wikimedia.org/wiki/File:Mclaren_Logo_2021.svg) | 스피드마크만 보이게 자름 |
| `haas.svg` | [Haas F1 Team Logo.svg](https://commons.wikimedia.org/wiki/File:Haas_F1_Team_Logo.svg) | 원형 엠블럼만 보이게 자름 |
| `alpine.svg` | [Alpine F1 Team Logo.svg](https://commons.wikimedia.org/wiki/File:Alpine_F1_Team_Logo.svg) | A 엠블럼만 남기고 밝은 파랑(`#00a1e8`)으로 |
| `red_bull.svg` | [Red Bull Racing Logo 2026.svg](https://en.wikipedia.org/wiki/File:Red_Bull_Racing_Logo_2026.svg) | 배경·글자를 빼고 노란 태양과 빨간 황소 두 마리 엠블럼만 남김 |
| `audi.svg` | [Simple Icons — audi](https://simpleicons.org/) (CC0) | 엠블럼 여백을 자르고 흰색으로 |
| `aston_martin.svg` | [Simple Icons — astonmartin](https://simpleicons.org/) (CC0) | 엠블럼 여백을 자르고 흰색으로 |
| `cadillac.svg` | [Simple Icons — cadillac](https://simpleicons.org/) (CC0) | 엠블럼 여백을 자르고 흰색으로 |
| `rb.svg` | [VCARB F1 logo.svg](https://en.wikipedia.org/wiki/File:VCARB_F1_logo.svg) | 중앙 레이싱 불스 엠블럼만 남기고 흰색으로 |

`ferrari.webp` · `williams.webp` 는 직접 구해 넣은 파일이다(여백을 잘라 내고 크기만 줄임. 흰 배경이면 투명으로 바꿈).
