#!/usr/bin/env python3
"""
agent-memory-hub — hook de regra (UserPromptSubmit): "verifica, nao infere".

A regra existia em dois lugares que o agente pode nao abrir: a skill
~/.claude/skills/verifica-nao-infere (precisa ser invocada) e a memoria do projeto
(entra no SessionStart e envelhece no contexto). Este hook a reinjeta a cada prompt,
que e o unico ponto onde um hook consegue garantir presenca.

Limite honesto: hook nao detecta inferencia em prosa. Ele garante a regra em contexto;
o bloqueio de comando destrutivo continua sendo trabalho do guard.py.

Saida (stdout, formato UserPromptSubmit):
  {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": "..."}}

Nunca derruba a sessao: erro -> sai sem contexto.
"""
import json
import sys

REGRA = """<regra-permanente id="verifica-nao-infere">
Nunca aceitar sinal indireto como prova do fato. Medir a coisa em si.

- Antes de afirmar, dizer qual medida sustenta a afirmacao. Sem medida, dizer que nao sabe.
- Exit code, "o processo existe?", ultima linha do log e total em bytes NAO sao prova:
  o sinal e sobre o processo, nao sobre o trabalho. Medir cobertura, bytes lidos,
  contagem de linhas e marcadores de erro.
- Erro nunca e engolido: `continue` em excecao vira linha com marcador e contagem.
- Porta de cobertura em job longo: indexados + pulados + erros == enumerados, por motivo.
  Se nao fecha, o resultado nao vale.
- Comparacao entre dois discos/maquinas: listagem exaustiva dos dois lados, sem filtro de
  extensao e sem skip de diretorio, caminho normalizado para NFC. Indice assimetrico
  transforma arquivo presente nos dois lados em "unico".
- Antes de qualquer delecao: contar arquivos (nao bytes) e reportar quantos existem so de
  um lado, esperando zero. Nada e deletado sem decisao explicita do usuario.
- Detalhe e scripts de cobertura: skill verifica-nao-infere.
</regra-permanente>"""


def main():
    try:
        sys.stdin.read()
    except Exception:
        pass
    print(json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit",
            "additionalContext": REGRA,
        }
    }, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit(0)
