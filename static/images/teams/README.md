# 팀 로고

화면은 이 폴더의 파일을 **원래 색 그대로** 팀 이름 앞에 보여 준다. 파일이 없는 팀은 팀 컬러 사각형으로 표시된다.
파일을 넣거나 바꾼 뒤에는 새로고침만 하면 된다(서버를 다시 띄울 필요 없음).

## 파일 이름

`<팀 id>.svg` — webp·png 도 된다(같은 팀에 여러 개면 svg → webp → png 순으로 고른다).

| 팀 | 파일 이름 | 상태 |
|---|---|---|
| 메르세데스 | `mercedes` | 있음 |
| 페라리 | `ferrari` | 있음 |
| 레드불 | `red_bull` | 없음 |
| 맥라렌 | `mclaren` | 있음 |
| 레이싱 불스 | `rb` | 없음 |
| 알핀 | `alpine` | 없음 |
| 하스 | `haas` | 있음 |
| 아우디 | `audi` | 없음 |
| 윌리엄스 | `williams` | 있음 |
| 애스턴 마틴 | `aston_martin` | 없음 |
| 캐딜락 | `cadillac` | 없음 |

## 어떤 파일이 좋은가

- **배경이 투명**하고 **어두운 바탕에서 보이는** 것. 검은 글자 로고는 안 보인다 — 팀이 따로 내는 흰색(반전) 판을 쓴다.
- 글자가 긴 로고보다 **엠블럼**(정사각형~가로 2배 정도). 표에서는 32×24px 칸에 들어간다.
- SVG 가 가장 좋고, PNG·WebP 라면 가로 200px 이상.
- SVG 에 스크립트가 들어 있으면 테스트가 막는다(`tests/test_teams.py`).

## 지금 들어 있는 파일의 출처

모두 위키미디어 공용(commons.wikimedia.org)에 퍼블릭 도메인으로 올라와 있는 파일이다. 모양은 그대로이고, 보이는 영역을 엠블럼에 맞추거나
어두운 바탕에서 보이도록 색만 바꿨다. 로고는 각 팀의 등록 상표이므로 팀을 가리키는 용도로만 쓴다.

| 파일 | 원본 | 바꾼 것 |
|---|---|---|
| `mercedes.svg` | [Mercedes-Benz free logo.svg](https://commons.wikimedia.org/wiki/File:Mercedes-Benz_free_logo.svg) | 회색을 흰색으로 |
| `mclaren.svg` | [Mclaren Logo 2021.svg](https://commons.wikimedia.org/wiki/File:Mclaren_Logo_2021.svg) | 스피드마크만 보이게 자름 |
| `haas.svg` | [Haas F1 Team Logo.svg](https://commons.wikimedia.org/wiki/File:Haas_F1_Team_Logo.svg) | 원형 엠블럼만 보이게 자름 |

`ferrari.webp` · `williams.webp` 는 직접 구해 넣은 파일이다(여백을 잘라 내고 크기만 줄임. 흰 배경이면 투명으로 바꿈).
